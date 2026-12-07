"""Read leaflet photos with Claude and sort the text into the Leaflet tab's sections.

English: copied from the leaflet. Arabic: copied from the leaflet's Arabic side when there is one,
otherwise translated from the English with the glossary (app.arabic). Nothing is summarised.

Speed: the 14 sections are read in 3 groups at the same time (each answer is shorter, so all three finish
sooner than one long answer), and missing Arabic is translated as soon as each group is back.
"""

import base64
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor, as_completed

from app.arabic import TranslationError, translate_text
from leaflet_tool.sections import KEYS, NA, SECTIONS

MODEL = os.environ.get("LEAFLET_MODEL", "claude-sonnet-5-5")
MAX_PHOTOS = 20

# Read in parallel; roughly equal amounts of text in each group
GROUPS = [
    ["uses", "dosage", "how_to_take", "missed_dose", "overdose"],
    ["do_not_use_if", "warnings", "pregnancy", "food_alcohol", "driving"],
    ["interactions", "side_effects", "serious_side_effects", "storage"],
]
assert sorted(k for g in GROUPS for k in g) == sorted(KEYS)

SYSTEM = """You read photos of a medicine's patient information leaflet sold in Jordan, and copy its text into sections.

Rules:
- Copy the leaflet's own words. Do not summarise, shorten, reword, add or remove anything.
- Keep every number, dose, unit, frequency, age group and warning exactly as printed.
- Join lines that were only broken by the page layout. Keep lists as lines starting with "- ".
- Put each part of the leaflet under the section it belongs to (all sections are defined below so you know
  where things go). If a part fits two sections, put it in the more specific one. If a section is not in the
  leaflet, write "N/A".
- The photos may be in any order and may show both sides. Use all of them.
- "en": the English text. "ar": the same section copied from the leaflet's Arabic text if the leaflet has
  Arabic; null if it has none. Never translate yourself.
- If you cannot read a word clearly, write [?] in its place and add the section key to "unclear".

All sections:
{sections}

Answer ONLY these sections now: {wanted}.{extra}
Answer with JSON only, in this shape:
{{{head}"sections": {{"<key>": {{"en": "...", "ar": "..." or null}}, ...}}, "unclear": ["<key>", ...]}}"""

EXTRA_FIRST = """
Also give medicine_name (the trade name and strength as printed, e.g. "Panadol Extra 500 mg / 65 mg") and
leaflet_date (when the leaflet was last revised, as YYYY-MM, or "N/A")."""


class ExtractionError(RuntimeError):
    pass


def _client():
    import anthropic

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise ExtractionError("ANTHROPIC_API_KEY is not set")
    # New accounts have low per-minute limits: wait and retry instead of failing
    return anthropic.Anthropic(api_key=key, max_retries=6)


def _system(group: list[str], first: bool) -> str:
    lines = "\n".join(f'- "{key}" ({title}): {hint}' for title, key, hint in SECTIONS)
    return SYSTEM.format(sections=lines, wanted=", ".join(group), extra=EXTRA_FIRST if first else "",
                         head='"medicine_name": "...", "leaflet_date": "...", ' if first else "")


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


def _read_group(client, images: list[dict], group: list[str], first: bool) -> dict:
    content = images + [{"type": "text", "text": "Copy these sections from the leaflet. JSON only: " + ", ".join(group)}]
    response = client.messages.create(model=MODEL, max_tokens=8000, system=_system(group, first),
                                      messages=[{"role": "user", "content": content}])
    return _parse("".join(b.text for b in response.content if b.type == "text"))


def read_leaflet(photos: list[bytes], client=None, translate_client=None) -> dict:
    """Returns {"medicine_name", "leaflet_date", "fields": {key: {"en", "ar", "ar_source"}}, "flags": [...]}."""
    if not photos:
        raise ExtractionError("Take at least one photo")
    if len(photos) > MAX_PHOTOS:
        raise ExtractionError(f"At most {MAX_PHOTOS} photos per leaflet")
    images = [{"type": "image", "source": {"type": "base64", "media_type": _media_type(p),
                                           "data": base64.b64encode(p).decode()}} for p in photos]
    client = client or _client()

    fields, flags, info = {}, [], {}

    def translate(key):
        try:
            return key, translate_text(fields[key]["en"], key, client=translate_client), None
        except TranslationError as e:  # the check rejected this one translation: the pharmacist writes it
            return key, "", str(e)
        # Anything else (out of credit, bad key, AI down) is raised, so the pharmacist sees why

    with ThreadPoolExecutor(max_workers=len(GROUPS) + 6) as pool:
        reads = {pool.submit(_read_group, client, images, g, i == 0): (i, g) for i, g in enumerate(GROUPS)}
        translations = []
        for done in as_completed(reads):
            i, group = reads[done]
            data = done.result()  # an error in any group fails the leaflet, so nothing half-read is saved
            if i == 0:
                info = data
            unclear = {k for k in data.get("unclear") or [] if k in group}
            for key in group:
                raw = data["sections"].get(key) or {}
                en = _clean(raw.get("en")) or NA
                ar = _clean(raw.get("ar"))
                if en == NA:
                    ar = ar or NA
                fields[key] = {"en": en, "ar": ar, "ar_source": "leaflet" if ar and ar != NA else None}
                if key in unclear or "[?]" in en or "[?]" in (ar or ""):
                    flags.append({"key": key, "issue": "unclear"})
                if ar is None:
                    translations.append(pool.submit(translate, key))  # start now, don't wait for other groups
        for done in as_completed(translations):
            key, ar, error = done.result()
            fields[key].update(ar=ar, ar_source="translated" if ar else None)
            if error:
                flags.append({"key": key, "issue": "translation_failed"})

    date = _clean(info.get("leaflet_date")) or NA
    if date != NA and not re.fullmatch(r"\d{4}-\d{2}", date):
        flags.append({"key": "leaflet_date", "issue": "check_date"})
    return {"medicine_name": _clean(info.get("medicine_name")) or "", "leaflet_date": date,
            "fields": {k: fields[k] for k in KEYS}, "flags": flags}


def translate_field(key: str, english: str, client=None) -> str:
    """Translate one edited English field again. Raises TranslationError if the result fails the checks."""
    if not english or english.strip().upper() == NA:
        return NA
    return translate_text(english, key, client=client)
