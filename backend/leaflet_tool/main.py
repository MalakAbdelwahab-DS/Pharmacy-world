"""Leaflet tool web app. Run: uvicorn leaflet_tool.main:app

Settings (environment variables):
    TOOL_ACCESS_CODE     the code pharmacists type to get in
    TOOL_SECRET          random string used to sign the sign-in cookie
    ANTHROPIC_API_KEY    for reading leaflets and translating
    APPS_SCRIPT_URL      the Apps Script web app link (see google_apps_script.js)
    APPS_SCRIPT_SECRET   the SECRET set in the Apps Script
    TOOL_COOKIE_SECURE   "0" only for local testing over http
"""

import base64
import hashlib
import hmac
import os
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from leaflet_tool import extract, google
from leaflet_tool.sections import KEYS, NA, SECTIONS, TITLES

STATIC = Path(__file__).with_name("static")
COOKIE = "leaflet_tool"
SESSION_SECONDS = 12 * 3600
MAX_PHOTO_BYTES = 8 * 1024 * 1024
ID_PATTERN = re.compile(r"^[A-Z0-9][A-Z0-9\-_/]{0,30}$")

app = FastAPI(title="Pharmacy World leaflet tool", docs_url=None, redoc_url=None)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


# ---------- sign in: access code + name, signed cookie ----------

def _secret() -> bytes:
    secret = os.environ.get("TOOL_SECRET")
    if not secret:
        raise HTTPException(500, "TOOL_SECRET is not set")
    return secret.encode()


def _sign(name: str, expires: int) -> str:
    payload = base64.urlsafe_b64encode(f"{expires}|{name}".encode()).decode()
    sig = hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()
    return f"{payload}.{sig}"


def current_user(request: Request) -> str:
    token = request.cookies.get(COOKIE, "")
    payload, _, sig = token.rpartition(".")
    if not payload or not hmac.compare_digest(sig, hmac.new(_secret(), payload.encode(), hashlib.sha256).hexdigest()):
        raise HTTPException(401, "Please sign in")
    expires, _, name = base64.urlsafe_b64decode(payload.encode()).decode().partition("|")
    if int(expires) < time.time():
        raise HTTPException(401, "Please sign in again")
    return name


_failures: dict[str, list[float]] = defaultdict(list)


class Login(BaseModel):
    name: str
    code: str


@app.post("/api/login")
def login(body: Login, request: Request, response: Response):
    ip = request.client.host if request.client else "?"
    recent = [t for t in _failures[ip] if t > time.time() - 900]
    _failures[ip] = recent
    if len(recent) >= 10:
        raise HTTPException(429, "Too many tries. Wait 15 minutes.")
    expected = os.environ.get("TOOL_ACCESS_CODE")
    name = re.sub(r"\s+", " ", body.name).strip()[:60]
    if not expected or not hmac.compare_digest(body.code.strip(), expected):
        _failures[ip].append(time.time())
        raise HTTPException(401, "Wrong access code")
    if len(name) < 2:
        raise HTTPException(400, "Type your full name")
    response.set_cookie(COOKIE, _sign(name, int(time.time()) + SESSION_SECONDS), max_age=SESSION_SECONDS,
                        httponly=True, samesite="lax", secure=os.environ.get("TOOL_COOKIE_SECURE", "1") != "0")
    return {"name": name}


@app.post("/api/logout")
def logout(response: Response):
    response.delete_cookie(COOKIE)
    return {"ok": True}


@app.get("/api/me")
def me(user: str = Depends(current_user)):
    return {"name": user, "sections": [{"key": k, "title": t} for t, k, _ in SECTIONS]}


# ---------- leaflets ----------

def _leaflet_id(raw: str) -> str:
    value = raw.strip().upper().replace(" ", "")
    if not ID_PATTERN.match(value):
        raise HTTPException(400, "Leaflet ID: use letters, numbers and dashes only, e.g. LF-000123")
    return value


def _google(fn, *args):
    try:
        return fn(*args)
    except google.GoogleError as e:
        raise HTTPException(502, f"Google Drive / Sheet: {e}") from e


@app.get("/api/leaflets/{leaflet_id}")
def check(leaflet_id: str, user: str = Depends(current_user)):
    """Is there already a row for this ID? Lets the tool warn before overwriting."""
    row = _google(google.get_row, _leaflet_id(leaflet_id))
    if not row:
        return {"exists": False}
    return {"exists": True, "checked_by": row.get("Checked By") or None, "checked_at": row.get("Checked At") or None}


def _row_values(fields: dict, leaflet_date: str, folder_url: str | None, checked_by: str | None,
                checked_at: str | None) -> dict:
    values = {"Leaflet Date": leaflet_date or NA, "Checked By": checked_by or "", "Checked At": checked_at or ""}
    for key in KEYS:
        f = fields.get(key) or {}
        values[TITLES[key]] = (f.get("en") or "").strip() or NA
        values[f"{TITLES[key]} (AR)"] = (f.get("ar") or "").strip() or NA
    if folder_url:
        values["Insert photo reference (optional)"] = folder_url
    return values


@app.post("/api/read")
async def read(leaflet_id: str = Form(...), photos: list[UploadFile] = File(...), user: str = Depends(current_user)):
    """Save the photos to Drive, read them with the AI, and write the row as a draft (no Checked By yet)."""
    leaflet_id = _leaflet_id(leaflet_id)
    images = []
    for p in photos:
        data = await p.read()
        if len(data) > MAX_PHOTO_BYTES:
            raise HTTPException(400, "A photo is too large. Take it again.")
        images.append((data, p.content_type or "image/jpeg"))

    def run():
        with ThreadPoolExecutor(max_workers=2) as pool:
            saving = pool.submit(google.save_photos, leaflet_id, images)
            reading = pool.submit(extract.read_leaflet, [b for b, _ in images])
            try:
                result = reading.result()
            except extract.ExtractionError as e:
                raise HTTPException(422, str(e)) from e
            try:
                folder_url = saving.result()
            except google.GoogleError as e:
                raise HTTPException(502, f"Photos could not be saved to Drive: {e}") from e
        return result, folder_url

    import anyio

    result, folder_url = await anyio.to_thread.run_sync(run)
    existed = _google(google.write_row, leaflet_id,
                      _row_values(result["fields"], result["leaflet_date"], folder_url, None, None))
    return {"leaflet_id": leaflet_id, "folder_url": folder_url, "existed": existed, **result}


class Translate(BaseModel):
    key: str
    en: str


@app.post("/api/translate")
def translate(body: Translate, user: str = Depends(current_user)):
    if body.key not in KEYS:
        raise HTTPException(400, "Unknown section")
    try:
        return {"ar": extract.translate_field(body.key, body.en)}
    except Exception as e:
        raise HTTPException(422, f"Translation failed, please write the Arabic yourself ({e})") from e


class Confirm(BaseModel):
    leaflet_id: str
    leaflet_date: str
    fields: dict
    folder_url: str | None = None


@app.post("/api/confirm")
def confirm(body: Confirm, user: str = Depends(current_user)):
    """The pharmacist checked every section: write the final text with Checked By / Checked At."""
    leaflet_id = _leaflet_id(body.leaflet_id)
    missing = [TITLES[k] for k in KEYS if not ((body.fields.get(k) or {}).get("en") or "").strip()]
    if missing:
        raise HTTPException(400, "Fill or write N/A in: " + ", ".join(missing))
    now = datetime.now(timezone.utc).isoformat()
    _google(google.write_row, leaflet_id, _row_values(body.fields, body.leaflet_date, body.folder_url, user, now))
    return {"leaflet_id": leaflet_id, "checked_by": user, "checked_at": now}


@app.get("/health")
def health():
    return {"status": "ok"}


@app.get("/")
def index():
    return FileResponse(STATIC / "index.html", headers={"Cache-Control": "no-cache"})
