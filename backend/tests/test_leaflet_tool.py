"""Leaflet tool: sign in, read, confirm, and the AI answer parsing. Google and the AI are faked."""

import json

import pytest
from fastapi.testclient import TestClient

from leaflet_tool import extract, google
from leaflet_tool import main as tool
from leaflet_tool.sections import KEYS, LEAFLET_HEADERS

JPEG = b"\xff\xd8\xff\xe0" + b"0" * 100


class FakeClient:
    def __init__(self, answers):
        self.answers = list(answers)
        self.messages = self
        self.calls = []

    def create(self, **kwargs):
        self.calls.append(kwargs)
        text = self.answers.pop(0)
        return type("R", (), {"content": [type("B", (), {"type": "text", "text": text})()]})()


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
    body = r.json()
    assert body["leaflet_id"] == "LF-000123" and body["existed"] is False
    row = fake_google["LF-000123"]
    assert row["Uses"] == "Pain and fever." and row["Uses (AR)"] == "الألم والحرارة."
    assert row["Checked By"] == "" and row["Insert photo reference (optional)"].endswith("LF-000123")
    assert set(row) <= set(LEAFLET_HEADERS)

    fields = {k: dict(v) for k, v in result["fields"].items()}
    fields["uses"]["en"] = "Pain and fever (edited)."
    r = client.post("/api/confirm", json={"leaflet_id": "LF-000123", "leaflet_date": "2025-03", "fields": fields,
                                          "folder_url": body["folder_url"]})
    assert r.status_code == 200, r.text
    assert fake_google["LF-000123"]["Checked By"] == "Dr. Test"
    assert fake_google["LF-000123"]["Uses"] == "Pain and fever (edited)."
    assert client.get("/api/leaflets/LF-000123").json()["exists"] is True


def test_confirm_needs_every_section(client, fake_google):
    sign_in(client)
    r = client.post("/api/confirm", json={"leaflet_id": "LF-1", "leaflet_date": "N/A", "fields": {"uses": {"en": "x"}}})
    assert r.status_code == 400 and "Dosing" in r.json()["detail"]


def test_bad_leaflet_id(client, fake_google):
    sign_in(client)
    r = client.post("/api/read", data={"leaflet_id": "<script>"}, files=[("photos", ("p.jpg", JPEG, "image/jpeg"))])
    assert r.status_code == 400


def test_read_leaflet_parses_and_translates_missing_arabic():
    answer = {
        "medicine_name": "Panadol 500 mg", "leaflet_date": "2025-03", "unclear": ["storage"],
        "sections": {
            "uses": {"en": "Pain and fever.", "ar": "الألم والحرارة."},
            "dosage": {"en": "Take 2 tablets every 4 hours. Max 8 tablets in 24 hours.", "ar": None},
            "storage": {"en": "Store below 25 [?]", "ar": None},
        },
    }
    reader = FakeClient([json.dumps(answer, ensure_ascii=False)])
    translator = FakeClient(["تناول قرصين كل 4 ساعات. الحد الأقصى 8 أقراص خلال 24 ساعة.",
                             "يُحفظ بدرجة حرارة أقل من 25 [?]"])
    out = extract.read_leaflet([JPEG], client=reader, translate_client=translator)
    f = out["fields"]
    assert f["uses"]["ar_source"] == "leaflet"
    assert f["dosage"]["ar_source"] == "translated" and "24" in f["dosage"]["ar"]
    assert f["overdose"] == {"en": "N/A", "ar": "N/A", "ar_source": None}
    assert {"key": "storage", "issue": "unclear"} in out["flags"]
    assert reader.calls[0]["messages"][0]["content"][0]["source"]["media_type"] == "image/jpeg"


def test_read_leaflet_keeps_going_when_a_translation_fails():
    answer = {"medicine_name": "X", "leaflet_date": "N/A",
              "sections": {"dosage": {"en": "Take 2 tablets every 4 hours.", "ar": None}}}
    reader = FakeClient([json.dumps(answer)])
    translator = FakeClient(["تناول قرصين."])  # "4" missing: rejected by the number check
    out = extract.read_leaflet([JPEG], client=reader, translate_client=translator)
    assert out["fields"]["dosage"]["ar"] == ""
    assert {"key": "dosage", "issue": "translation_failed"} in out["flags"]


def test_rejects_non_images():
    with pytest.raises(extract.ExtractionError):
        extract.read_leaflet([b"not an image"], client=FakeClient([]))
