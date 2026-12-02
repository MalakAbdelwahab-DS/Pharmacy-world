"""Arabic: glossary, checks on AI output, and the name script (with a fake AI, no API calls)."""

import json

import psycopg
import pytest

from app import arabic
from app.db import DATABASE_URL, query
from scripts import translate_names


class FakeClient:
    """Stands in for anthropic.Anthropic: returns queued answers in order."""

    def __init__(self, answers):
        self.answers = list(answers)
        self.calls = 0
        self.messages = self

    def create(self, **kwargs):
        self.calls += 1
        text = self.answers.pop(0)
        return type("R", (), {"content": [type("B", (), {"type": "text", "text": text})()]})()


def test_glossary_covers_sheet_lists():
    g = arabic.glossary()
    for form in ["Tablet", "Capsule", "Syrup", "Orodispersible tablet", "Vaginal tablet"]:
        assert arabic.term("dosage_form", form)
    assert arabic.term("rx_status", "Controlled") == "دواء مراقب"
    assert arabic.term("dosage_form", "tablet") == "قرص"
    assert arabic.term("route", "Unknown") is None
    assert all(arabic.ARABIC.search(v) for table in g.values() for v in table.values() if v != "%")


def test_check_arabic():
    assert arabic.check_arabic("بنادول إكسترا") == []
    assert arabic.check_arabic("كونكور XR") == []
    assert arabic.check_arabic("Panadol") != []
    assert "English left: extra" in arabic.check_arabic("بنادول extra")[0]


def test_transliterate_keeps_only_valid_answers():
    client = FakeClient([json.dumps(["بنادول", "Augmentin"], ensure_ascii=False)])
    assert arabic.transliterate("brand", ["Panadol", "Augmentin"], client=client) == {"Panadol": "بنادول"}


def test_transliterate_rejects_misaligned_batch():
    client = FakeClient([json.dumps(["بنادول"], ensure_ascii=False)])
    assert arabic.transliterate("brand", ["Panadol", "Augmentin"], client=client) == {}


def test_translate_text_keeps_numbers():
    ok = FakeClient(["تناول قرصاً واحداً كل 8 ساعات. لا تتجاوز 4 أقراص في اليوم."])
    assert arabic.translate_text("Take 1 tablet every 8 hours. Do not take more than 4 tablets a day.", "dosage",
                                 client=ok).startswith("تناول")
    lost = FakeClient(["تناول قرصاً كل 8 ساعات."])  # "4 tablets a day" dropped
    with pytest.raises(arabic.TranslationError):
        arabic.translate_text("Take 1 tablet every 8 hours. Do not take more than 4 tablets a day.", "dosage",
                              client=lost)


def test_translate_text_accepts_arabic_digits():
    client = FakeClient(["تناول قرصاً واحداً كل ٨ ساعات."])
    assert arabic.translate_text("Take 1 tablet every 8 hours.", "dosage", client=client)


def test_name_script_saves_reuses_and_respects_manual():
    names = ["Zzarabtest One", "Zzarabtest Two"]
    with psycopg.connect(DATABASE_URL) as conn:
        for n in names:
            conn.execute("INSERT INTO ingredients (name_en) VALUES (%s)", (n,))
        conn.execute("INSERT INTO translations (kind, source_en, text_ar, method) "
                     "VALUES ('ingredient', 'Zzarabtest Two', 'يدوي', 'manual')")
    try:
        client = FakeClient([json.dumps(["واحد"], ensure_ascii=False)])
        translate_names.run(DATABASE_URL, ["ingredient"], True, client=client, only=set(names))
        rows = {r["name_en"]: r["name_ar"] for r in
                query("SELECT name_en, name_ar FROM ingredients WHERE name_en LIKE 'Zzarabtest%%'")}
        assert rows == {"Zzarabtest One": "واحد", "Zzarabtest Two": "يدوي"}
        assert client.calls == 1

        again = FakeClient([])
        summary = translate_names.run(DATABASE_URL, ["ingredient"], True, client=again, only=set(names))
        assert again.calls == 0 and summary["ingredient"]["to_translate"] == 0
    finally:
        with psycopg.connect(DATABASE_URL) as conn:
            conn.execute("DELETE FROM ingredients WHERE name_en LIKE 'Zzarabtest%%'")
            conn.execute("DELETE FROM translations WHERE source_en LIKE 'Zzarabtest%%'")
