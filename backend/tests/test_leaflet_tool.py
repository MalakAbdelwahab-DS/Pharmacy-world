"""Leaflet tool: sign in, read, confirm, and the AI answer parsing. Google and the AI are faked."""

import json
import time

import pytest
from fastapi.testclient import TestClient

from leaflet_tool import extract, google
from leaflet_tool import main as tool
from leaflet_tool.sections import KEYS, LEAFLET_HEADERS

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


class FakeClient:
    """Stands in for anthropic.Anthropic. answer(kwargs) -> text; safe for parallel calls."""

    def __init__(self, answer):
        self.answer = answer
        self.messages = self
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        return type("R", (), {"content": [type("B", (), {"type": "text", "text": self.answer(kwargs)})()]})()


def wait_for(client, job_id, status):
    for _ in range(100):
        job = client.get(f"/api/jobs/{job_id}").json()
        if job["status"] == status:
            return job
        time.sleep(0.02)
    raise AssertionError(job)


@pytest.fixture
def client(monkeypatch):
    monkeypatch.setenv("TOOL_SECRET", "test-secret")
    monkeypatch.setenv("TOOL_ACCESS_CODE", "pharma-123")
    tool._failures.clear()
    return TestClient(tool.app, base_url="https://testserver")


@pytest.fixture
def fake_google(monkeypatch):
    rows = {}

    def write_row(leaflet_id, values):
        existed = leaflet_id in rows
        rows.setdefault(leaflet_id, {}).update(values)
        return existed

    monkeypatch.setattr(google, "save_photos", lambda lid, photos: f"https://drive.google.com/drive/folders/{lid}")
    monkeypatch.setattr(google, "write_row", write_row)
    monkeypatch.setattr(google, "get_row", lambda lid: rows.get(lid))
    return rows


def sign_in(client):
    r = client.post("/api/login", json={"name": "Dr. Test", "code": "pharma-123"})
    assert r.status_code == 200


def test_headers_match_dads_sheet():
    assert len(LEAFLET_HEADERS) == 33
    assert LEAFLET_HEADERS[0] == "Leaflet ID" and LEAFLET_HEADERS[15] == "Leaflet Date"
    assert LEAFLET_HEADERS[-3:] == ["Insert photo reference (optional)", "Checked By", "Checked At"]


def test_login(client):
    assert client.get("/api/me").status_code == 401
    assert client.post("/api/login", json={"name": "Dr. Test", "code": "wrong"}).status_code == 401
    sign_in(client)
    me = client.get("/api/me").json()
    assert me["name"] == "Dr. Test" and len(me["sections"]) == 14


def test_page_loads(client):
    r = client.get("/")
    assert r.status_code == 200 and "Leaflet tool" in r.text


def test_read_and_confirm(client, fake_google, monkeypatch):
    result = {"medicine_name": "Panadol 500 mg", "leaflet_date": "2025-03", "flags": [],
              "fields": {k: {"en": "N/A", "ar": "N/A", "ar_source": None} for k in KEYS}}
    result["fields"]["uses"] = {"en": "Pain and fever.", "ar": "الألم والحرارة.", "ar_source": "leaflet"}
    monkeypatch.setattr(extract, "read_leaflet", lambda photos: result)
    sign_in(client)

    r = client.post("/api/read", data={"leaflet_id": " lf-000123 "}, files=[("photos", ("p1.jpg", JPEG, "image/jpeg"))])
    assert r.status_code == 200, r.text
    assert r.json()["leaflet_id"] == "LF-000123" and r.json()["status"] in ("waiting", "reading", "ready")
    body = wait_for(client, r.json()["id"], "ready")
    assert body["existed"] is False and body["result"]["medicine_name"] == "Panadol 500 mg"
    assert [j["leaflet_id"] for j in client.get("/api/jobs").json()] == ["LF-000123"]
    row = fake_google["LF-000123"]
    assert row["Uses"] == "Pain and fever." and row["Uses (AR)"] == "الألم والحرارة."
    assert row["Checked By"] == "" and row["Insert photo reference (optional)"].endswith("LF-000123")
    assert set(row) <= set(LEAFLET_HEADERS)

    fields = {k: dict(v) for k, v in result["fields"].items()}
    fields["uses"]["en"] = "Pain and fever (edited)."
    r = client.post("/api/confirm", json={"leaflet_id": "LF-000123", "leaflet_date": "2025-03", "fields": fields,
                                          "folder_url": body["folder_url"], "job_id": body["id"]})
    assert r.status_code == 200, r.text
    assert fake_google["LF-000123"]["Checked By"] == "Dr. Test"
    assert fake_google["LF-000123"]["Uses"] == "Pain and fever (edited)."
    assert client.get("/api/leaflets/LF-000123").json()["exists"] is True
    assert client.get(f"/api/jobs/{body['id']}").json()["status"] == "saved"


def test_confirm_needs_every_section(client, fake_google):
    sign_in(client)
    r = client.post("/api/confirm", json={"leaflet_id": "LF-1", "leaflet_date": "N/A", "fields": {"uses": {"en": "x"}}})
    assert r.status_code == 400 and "Dosing" in r.json()["detail"]


def test_bad_leaflet_id(client, fake_google):
    sign_in(client)
    r = client.post("/api/read", data={"leaflet_id": "<script>"}, files=[("photos", ("p.jpg", JPEG, "image/jpeg"))])
    assert r.status_code == 400


ANSWER = {
    "medicine_name": "Panadol 500 mg", "leaflet_date": "2025-03", "unclear": ["storage"],
    "sections": {
        "uses": {"en": "Pain and fever.", "ar": "الألم والحرارة."},
        "dosage": {"en": "Take 2 tablets every 4 hours. Max 8 tablets in 24 hours.", "ar": None},
        "storage": {"en": "Store below 25 [?]", "ar": None},
    },
}
TRANSLATIONS = {"dosage": "تناول قرصين كل 4 ساعات. الحد الأقصى 8 أقراص خلال 24 ساعة.",
                "storage": "يُحفظ بدرجة حرارة أقل من 25 [?]"}


def section_of(kwargs):
    return kwargs["messages"][0]["content"].split("\n")[0].removeprefix("Section: ")


def test_read_leaflet_in_three_parallel_parts():
    reader = FakeClient(lambda kw: json.dumps(ANSWER, ensure_ascii=False))
    translator = FakeClient(lambda kw: TRANSLATIONS[section_of(kw)])
    out = extract.read_leaflet([JPEG], client=reader, translate_client=translator)
    assert len(reader.calls) == 3  # one per group, sent at the same time
    asked = [c["messages"][0]["content"][-1]["text"] for c in reader.calls]
    assert all(any(k in a for k in g) for a, g in zip(sorted(asked), sorted(", ".join(g) for g in extract.GROUPS)))
    f = out["fields"]
    assert list(f) == KEYS
    assert out["medicine_name"] == "Panadol 500 mg"
    assert f["uses"]["ar_source"] == "leaflet"
    assert f["dosage"]["ar_source"] == "translated" and "24" in f["dosage"]["ar"]
    assert f["overdose"] == {"en": "N/A", "ar": "N/A", "ar_source": None}
    assert {"key": "storage", "issue": "unclear"} in out["flags"]
    assert len(translator.calls) == 2  # only sections without Arabic on the leaflet


def test_read_leaflet_keeps_going_when_a_translation_fails():
    answer = {"medicine_name": "X", "leaflet_date": "N/A",
              "sections": {"dosage": {"en": "Take 2 tablets every 4 hours.", "ar": None}}}
    reader = FakeClient(lambda kw: json.dumps(answer))
    translator = FakeClient(lambda kw: "تناول قرصين.")  # "4" missing: rejected by the number check
    out = extract.read_leaflet([JPEG], client=reader, translate_client=translator)
    assert out["fields"]["dosage"]["ar"] == ""
    assert {"key": "dosage", "issue": "translation_failed"} in out["flags"]


def test_failed_job_is_reported(client, fake_google, monkeypatch):
    def boom(photos):
        raise extract.ExtractionError("The AI answer could not be read. Please try again.")
    monkeypatch.setattr(extract, "read_leaflet", boom)
    sign_in(client)
    r = client.post("/api/read", data={"leaflet_id": "LF-9"}, files=[("photos", ("p.jpg", JPEG, "image/jpeg"))])
    job = wait_for(client, r.json()["id"], "failed")
    assert "could not be read" in job["error"]
    assert client.delete(f"/api/jobs/{job['id']}").status_code == 200


def test_rejects_non_images():
    with pytest.raises(extract.ExtractionError):
        extract.read_leaflet([b"not an image"], client=FakeClient([]))


def test_friendly_errors():
    class E(Exception):
        def __init__(self, msg, status=None):
            super().__init__(msg)
            self.status_code = status
    assert tool.friendly_error(E("Your credit balance is too low to access the Anthropic API", 400)).startswith("no_credit:")
    assert tool.friendly_error(E("invalid x-api-key", 401)).startswith("bad_key:")
    assert tool.friendly_error(E("rate_limit_error", 429)).startswith("busy:")
    assert tool.friendly_error(E("Overloaded", 529)).startswith("ai_down:")
    assert tool.friendly_error(google.GoogleError("No Leaflet tab")).startswith("google:")


def test_out_of_credit_during_translation_fails_the_leaflet():
    class NoCredit(Exception):
        status_code = 400
    answer = {"medicine_name": "X", "leaflet_date": "N/A", "sections": {"dosage": {"en": "Take 2 tablets.", "ar": None}}}
    reader = FakeClient(lambda kw: json.dumps(answer))

    def broke(kw):
        raise NoCredit("Your credit balance is too low to access the Anthropic API")
    with pytest.raises(NoCredit):
        extract.read_leaflet([JPEG], client=reader, translate_client=FakeClient(broke))
