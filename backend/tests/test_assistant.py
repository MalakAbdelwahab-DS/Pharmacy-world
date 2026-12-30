"""AI assistant: finding medicines, follow-up questions, emergency judgement, symptom questions. The AI is faked."""

import json

import psycopg
import pytest

from app.db import DATABASE_URL, query_one
from app.routes import assistant


class FakeAI:
    """Answers the 'understand' step with `understood` and the answer step with `answer`; records both."""

    def __init__(self, understood=None, answer="It is made by GSK.\nSOURCES: {id}"):
        self.understood, self.answer = understood, answer
        self.messages = self
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if kwargs["system"] == assistant.UNDERSTAND:
            text = "not json" if self.understood is None else json.dumps(self.understood, ensure_ascii=False)
        else:
            text = self.answer
        return type("R", (), {"content": [type("B", (), {"type": "text", "text": text})()]})()

    def answer_calls(self):
        return [c for c in self.calls if c["system"] == assistant.SYSTEM]


def med(name):
    return query_one("SELECT id FROM products WHERE lower(trade_name_en) = lower(%s) ORDER BY id LIMIT 1", (name,))["id"]


def understood(**kw):
    return {"emergency": False, "question": kw.get("question", "q"), "medicines": kw.get("medicines", []),
            "condition": kw.get("condition")}


@pytest.fixture
def leaflet():
    """Give one sample medicine a checked 'uses' leaflet section for the test, then remove it."""
    pid = med("Advil liqui - gel")
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("""INSERT INTO clinical_sections (product_id, section, content_en, content_ar, reference, last_updated)
                        VALUES (%s, 'uses', 'Relief of fever and mild to moderate pain.', 'لتخفيف الحرارة والألم.',
                                'Patient leaflet (2025-03)', '2026-12-01')
                        ON CONFLICT (product_id, section) DO NOTHING""", (pid,))
    yield pid
    with psycopg.connect(DATABASE_URL) as conn:
        conn.execute("DELETE FROM clinical_sections WHERE product_id = %s AND reference = 'Patient leaflet (2025-03)'", (pid,))


def test_find_medicines_typos_and_ingredients():
    abizol = med("Abizol")
    assert abizol in assistant.find_medicines("abizol")
    assert abizol in assistant.find_medicines("Abizoll")          # typo
    assert abizol in assistant.find_medicines("aripiprazole", limit=5)  # by ingredient
    assert assistant.find_medicines("x") == []


def test_finds_medicines_named_in_the_question(client, monkeypatch):
    abizol = med("Abizol")
    fake = FakeAI(understood(question="Who makes Abizoll?", medicines=["Abizoll"]), answer=f"Made by X.\nSOURCES: {abizol}")
    monkeypatch.setattr(assistant, "_client", lambda: fake)
    ans = client.post("/assistant/ask", json={"question": "who makes abizoll"}).json()
    assert ans["kind"] == "answer" and ans["sources"][0]["medicine_id"] == abizol
    assert "Abizol" in fake.answer_calls()[0]["messages"][-1]["content"]


def test_follow_up_questions_get_the_conversation(client, monkeypatch):
    abizol = med("Abizol")
    fake = FakeAI(understood(question="Who makes Abizol?", medicines=["Abizol"]), answer=f"Nobel makes it.\nSOURCES: {abizol}")
    monkeypatch.setattr(assistant, "_client", lambda: fake)
    first = client.post("/assistant/ask", json={"question": "Who makes Abizol?"}).json()

    fake2 = FakeAI(understood(question="What forms does Abizol come in?", medicines=["Abizol"]),
                   answer=f"Tablets.\nSOURCES: {abizol}")
    monkeypatch.setattr(assistant, "_client", lambda: fake2)
    client.post("/assistant/ask", json={"question": "and what forms?", "chat_id": first["chat_id"]})
    understand_input = fake2.calls[0]["messages"][0]["content"]
    assert "Who makes Abizol?" in understand_input and "Nobel makes it." in understand_input
    sent = fake2.answer_calls()[0]["messages"]
    assert [m["role"] for m in sent] == ["user", "assistant", "user"]
    assert "What forms does Abizol come in?" in sent[-1]["content"]  # the rewritten question


def test_ai_judges_emergencies(client, monkeypatch):
    abizol = med("Abizol")
    # "took 2" used to trigger the emergency screen; now the AI decides it is a normal question
    fake = FakeAI(understood(question="I took 2 Abizol, can I take another?", medicines=["Abizol"]),
                  answer=f"Only follow the dose on the leaflet.\nSOURCES: {abizol}")
    monkeypatch.setattr(assistant, "_client", lambda: fake)
    assert client.post("/assistant/ask", json={"question": "I took 2 Abizol, can I take another?"}).json()["kind"] == "answer"

    monkeypatch.setattr(assistant, "_client", lambda: FakeAI({**understood(), "emergency": True}))
    assert client.post("/assistant/ask", json={"question": "my son drank the whole bottle"}).json()["kind"] == "safety"

    # Danger-to-life words are an emergency even if the AI disagrees
    monkeypatch.setattr(assistant, "_client", lambda: FakeAI(understood()))
    assert client.post("/assistant/ask", json={"question": "I can't breathe after taking it"}).json()["kind"] == "safety"

    # If the quick AI step fails, the cautious word list is used
    monkeypatch.setattr(assistant, "_client", lambda: FakeAI(None))
    assert client.post("/assistant/ask", json={"question": "I took 10 tablets"}).json()["kind"] == "safety"


def test_symptom_questions_use_leaflet_uses(client, monkeypatch, leaflet):
    fake = FakeAI(understood(question="What helps with fever?", condition="fever"),
                  answer=f"Advil liqui-gel is used for fever. Ask your pharmacist.\nSOURCES: {leaflet}")
    monkeypatch.setattr(assistant, "_client", lambda: fake)
    ans = client.post("/assistant/ask", json={"question": "what is good for fever?"}).json()
    assert ans["kind"] == "answer" and ans["sources"][0]["medicine_id"] == leaflet
    assert ans["sources"][0]["reference"] == "Patient leaflet (2025-03)"
    assert leaflet in assistant.medicines_for("fever")


def test_nothing_found_is_no_info(client, monkeypatch):
    monkeypatch.setattr(assistant, "_client", lambda: FakeAI(understood(question="What is zzqqx?", medicines=["zzqqx"])))
    assert client.post("/assistant/ask", json={"question": "what is zzqqx"}).json()["kind"] == "no_info"
