"""English to Arabic: fixed glossary terms, name transliteration, and leaflet text translation.

- List values (dosage form, route, release type, Rx status, status, units) come from glossary.json only.
- Names (brands, ingredients, manufacturers) are transliterated by Claude in batches.
- Leaflet text is translated by Claude, with the glossary terms given as required wording.

Every AI result is checked here before it is used: right number of items, Arabic letters present,
no leftover English words except codes like XR or B12.
"""

import json
import os
import re
from collections import Counter
from functools import lru_cache
from pathlib import Path

MODEL = os.environ.get("TRANSLATE_MODEL", "claude-sonnet-5-5")
BATCH = 50

ARABIC = re.compile(r"[؀-ۿ]")
# Latin tokens allowed to stay in Arabic output: short codes such as XR, SR, B12, D3, Q10, 5-HTP, plus % and numbers
ALLOWED_LATIN = re.compile(r"^[A-Z0-9][A-Z0-9\-+]{0,5}$")


@lru_cache
def glossary() -> dict:
    data = json.loads((Path(__file__).with_name("glossary.json")).read_text(encoding="utf-8"))
    data.pop("_about", None)
    return data


def term(kind: str, value: str | None) -> str | None:
    """Arabic for a list value (e.g. term('dosage_form', 'Tablet') -> 'قرص'); None when unknown."""
    if not value:
        return None
    table = glossary().get(kind, {})
    return table.get(value) or next((ar for en, ar in table.items() if en.lower() == value.lower()), None)


NAME_RULES = {
    "brand": "Brand (trade) names of medicines sold in Jordan. Transliterate by sound, the way Jordanian "
             "pharmacies and packs write them in Arabic (Panadol -> بنادول, Augmentin -> أوجمنتين). "
             "Do not translate meaning. Keep short codes such as XR, SR, B12, D3 in Latin letters. Keep numbers.",
    "ingredient": "Active ingredient names. Use the standard Arabic pharmaceutical name when one exists "
                  "(Paracetamol -> باراسيتامول, Amoxicillin -> أموكسيسيلين). Translate salt words "
                  "(sodium -> صوديوم, hydrochloride -> هيدروكلوريد). Translate plain words such as vitamin, "
                  "calcium, magnesium.",
    "manufacturer": "Pharmaceutical company names. Transliterate by sound; translate only generic words "
                    "(Pharma/Pharmaceuticals -> للأدوية, Laboratories/Labs -> مختبرات). Keep Latin letter "
                    "abbreviations (MS, JPM) as they are.",
}


class TranslationError(ValueError):
    pass


def _client():
    import anthropic

    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        raise TranslationError("ANTHROPIC_API_KEY is not set")
    return anthropic.Anthropic(api_key=key, max_retries=6)  # wait out per-minute limits instead of failing


def _ask(client, system: str, prompt: str, max_tokens: int) -> str:
    response = client.messages.create(model=MODEL, max_tokens=max_tokens, system=system,
                                      messages=[{"role": "user", "content": prompt}])
    return "".join(b.text for b in response.content if b.type == "text").strip()


def check_arabic(text: str) -> list[str]:
    """Problems with an Arabic result; empty list when it looks right."""
    problems = []
    if not ARABIC.search(text or ""):
        problems.append("no Arabic letters")
    leftover = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9\-+]*", text or "") if not ALLOWED_LATIN.match(w)]
    if leftover:
        problems.append("English left: " + ", ".join(leftover[:5]))
    return problems


def transliterate(kind: str, names: list[str], client=None) -> dict[str, str]:
    """{english: arabic} for the names that came back valid. Invalid ones are left out (reported by caller)."""
    if kind not in NAME_RULES:
        raise ValueError(kind)
    client = client or _client()
    system = ("You write Arabic names for a Jordanian pharmacy website. " + NAME_RULES[kind] +
              " Answer with a JSON array of strings only: one Arabic name per input name, same order.")
    result = {}
    for start in range(0, len(names), BATCH):
        batch = names[start:start + BATCH]
        text = _ask(client, system, json.dumps(batch, ensure_ascii=False), max_tokens=60 * len(batch) + 200)
        text = re.sub(r"^```(?:json)?|```$", "", text.strip()).strip()
        try:
            arabic = json.loads(text)
        except json.JSONDecodeError:
            continue
        if not isinstance(arabic, list) or len(arabic) != len(batch):
            continue  # misaligned answers are never guessed into place
        for en, ar in zip(batch, arabic):
            if isinstance(ar, str) and not check_arabic(ar):
                result[en] = ar.strip()
    return result


def translate_text(text: str, section: str, client=None) -> str:
    """Translate one leaflet field to Arabic. Raises TranslationError when the result fails the checks."""
    if not text or text.strip().upper() == "N/A":
        return text
    client = client or _client()
    words = {**glossary()["term"], **glossary()["unit"]}
    required = "\n".join(f"- {en} = {ar}" for en, ar in words.items())
    system = (
        "Translate patient leaflet text from English to Modern Standard Arabic for a Jordanian pharmacy website. "
        "Translate exactly: do not add, remove, soften or explain anything. Keep every number, dose, unit, "
        "frequency and warning. Keep one line per line of the source. Keep medicine names as written in the "
        "source. Use these terms:\n" + required + "\nAnswer with the Arabic text only."
    )
    arabic = _ask(client, system, f"Section: {section}\n\n{text}", max_tokens=4 * len(text) + 200)
    problems = [p for p in check_arabic(arabic) if not p.startswith("English left")]
    # Every number must survive. "1" and "2" may be written as words (واحد، قرصين), so they may be missing,
    # but no number may appear that is not in the English.
    src = Counter(re.findall(r"\d+(?:\.\d+)?", text))
    ar = Counter(re.findall(r"\d+(?:\.\d+)?", arabic.translate(str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789"))))
    lost = {n: c - ar[n] for n, c in src.items() if c > ar[n] and n not in ("1", "2")}
    added = {n for n in ar if n not in src}
    if lost or added:
        problems.append(f"numbers differ (missing {sorted(lost)}, added {sorted(added)})")
    if problems:
        raise TranslationError("; ".join(problems))
    return arabic
