"""Read leaflet photos with Claude and sort the text into the Leaflet tab's sections.

English: copied from the leaflet. Arabic: copied from the leaflet's Arabic side when there is one,
otherwise translated from the English with the glossary (app.arabic). Nothing is summarised.
"""

import base64
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor

from app.arabic import TranslationError, translate_text
from leaflet_tool.sections import KEYS, NA, SECTIONS

MODEL = os.environ.get("LEAFLET_MODEL", "claude-sonnet-5-5")
MAX_PHOTOS = 20

SYSTEM = """You read photos of a medicine's patient information leaflet sold in Jordan, and copy its text into sections.

Rules:
- Copy the leaflet's own words. Do not summarise, shorten, reword, add or remove anything.
- Keep every number, dose, unit, frequency, age group and warning exactly as printed.
- Join lines that were only broken by the page layout. Keep lists as lines starting with "- ".
- Put each part of the leaflet under the section it belongs to (definitions below). If a part fits two
  sections, put it in the more specific one. If a section is not in the leaflet, write "N/A".
- The photos may be in any order and may show both sides. Use all of them.
- "en": the English text. "ar": the same section copied from the leaflet's Arabic text if the leaflet has
  Arabic; null if it has none. Never translate yourself.
- If you cannot read a word clearly, write [?] in its place and add the section key to "unclear".
- medicine_name: the trade name and strength as printed (e.g. "Panadol Extra 500 mg / 65 mg").
- leaflet_date: when the leaflet was last revised, as YYYY-MM, or "N/A".

Sections:
{sections}

Answer with JSON only, in this shape:
{{"medicine_name": "...", "leaflet_date": "...", "sections": {{"uses": {{"en": "...", "ar": "..." or null}}, ...}},
"unclear": ["section_key", ...]}}"""


class ExtractionError(RuntimeError):
    pass


def _client():
    import anthropic

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise ExtractionError("ANTHROPIC_API_KEY is not set")
    return anthropic.Anthropic(api_key=key)


def _system():
    lines = "\n".join(f'- "{key}" ({title}): {hint}' for title, key, hint in SECTIONS)
    return SYSTEM.format(sections=lines)


def _media_type(data: bytes) -> str:
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    raise ExtractionError("Photos must be JPEG, PNG or WebP")


def _parse(text: str) -> dict:
    text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise ExtractionError("The AI answer could not be read. Please try again.") from e
    if not isinstance(data, dict) or not isinstance(data.get("sections"), dict):
        raise ExtractionError("The AI answer was incomplete. Please try again.")
    return data


def _clean(value) -> str | None:
    if value is None:
        return None
    value = str(value).strip()
    return value or None


def read_leaflet(photos: list[bytes], client=None, translate_client=None) -> dict:
    """Returns {"medicine_name", "leaflet_date", "fields": {key: {"en", "ar", "ar_source"}}, "flags": [...]}."""
    if not photos:
        raise ExtractionError("Take at least one photo")
    if len(photos) > MAX_PHOTOS:
        raise ExtractionError(f"At most {MAX_PHOTOS} photos per leaflet")
    client = client or _client()
    content = [
        {"type": "image", "source": {"type": "base64", "media_type": _media_type(p),
                                     "data": base64.b64encode(p).decode()}}
        for p in photos
    ]
    content.append({"type": "text", "text": "Copy this leaflet into the sections. JSON only."})
    response = client.messages.create(model=MODEL, max_tokens=12000, system=_system(),
                                      messages=[{"role": "user", "content": content}])
    data = _parse("".join(b.text for b in response.content if b.type == "text"))

    unclear = {k for k in data.get("unclear") or [] if k in KEYS}
    fields, flags = {}, []
    for key in KEYS:
        raw = data["sections"].get(key) or {}
        en = _clean(raw.get("en")) or NA
        ar = _clean(raw.get("ar"))
        fields[key] = {"en": en, "ar": ar, "ar_source": "leaflet" if ar else None}
        if key in unclear or "[?]" in en or "[?]" in (ar or ""):
            flags.append({"key": key, "issue": "unclear"})

    # Fill missing Arabic by translating the English, in parallel
    to_translate = [k for k in KEYS if fields[k]["ar"] is None]
    for k in to_translate:
        if fields[k]["en"] == NA:
            fields[k].update(ar=NA, ar_source=None)
    to_translate = [k for k in to_translate if fields[k]["en"] != NA]

    def work(key):
        try:
            return key, translate_text(fields[key]["en"], key, client=translate_client), None
        except (TranslationError, Exception) as e:  # one failed field must not lose the whole leaflet
            return key, "", str(e)

    if to_translate:
        with ThreadPoolExecutor(max_workers=6) as pool:
            for key, ar, error in pool.map(work, to_translate):
                fields[key].update(ar=ar, ar_source="translated" if ar else None)
                if error:
                    flags.append({"key": key, "issue": "translation_failed"})

    date = _clean(data.get("leaflet_date")) or NA
    if date != NA and not re.fullmatch(r"\d{4}-\d{2}", date):
        flags.append({"key": "leaflet_date", "issue": "check_date"})
    return {"medicine_name": _clean(data.get("medicine_name")) or "", "leaflet_date": date,
            "fields": fields, "flags": flags}


def translate_field(key: str, english: str, client=None) -> str:
    """Translate one edited English field again. Raises TranslationError if the result fails the checks."""
    if not english or english.strip().upper() == NA:
        return NA
    return translate_text(english, key, client=client)
