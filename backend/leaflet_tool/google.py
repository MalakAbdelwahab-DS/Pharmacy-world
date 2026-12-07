"""Talks to the Apps Script web app (google_apps_script.js), which saves photos to Drive and writes the
Leaflet tab of the Google Sheet as the account that owns them."""

import base64
import os

import httpx


class GoogleError(RuntimeError):
    pass


def _call(action: str, leaflet_id: str, **payload) -> dict:
    url, secret = os.environ.get("APPS_SCRIPT_URL"), os.environ.get("APPS_SCRIPT_SECRET")
    if not url or not secret:
        raise GoogleError("Google is not connected yet (APPS_SCRIPT_URL / APPS_SCRIPT_SECRET missing)")
    body = {"secret": secret, "action": action, "leaflet_id": leaflet_id, **payload}
    try:
        # Apps Script answers a POST with a redirect to the result, which must be fetched with GET
        r = httpx.post(url, json=body, follow_redirects=True, timeout=120)
        data = r.json()
    except Exception as e:
        raise GoogleError(f"Google did not answer: {e}") from e
    if not data.get("ok"):
        raise GoogleError(data.get("error") or "Google refused the request")
    return data


def save_photos(leaflet_id: str, photos: list[tuple[bytes, str]]) -> str:
    """Returns the Drive folder link."""
    items = [{"data": base64.b64encode(b).decode(), "mime": mime} for b, mime in photos]
    return _call("photos", leaflet_id, photos=items)["folder_url"]


def get_row(leaflet_id: str) -> dict | None:
    data = _call("get", leaflet_id)
    return data["row"] if data.get("exists") else None


def write_row(leaflet_id: str, values: dict) -> bool:
    """Write {header: value} into the leaflet's row (added if new). Returns True if the row already existed."""
    return _call("row", leaflet_id, values=values)["existed"]


def ping() -> str:
    return _call("ping", "PING")["sheet"]
