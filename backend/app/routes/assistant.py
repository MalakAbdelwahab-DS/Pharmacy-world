"""AI assistant: answers only from Pharmacy World's own data, with sources.

Three kinds of reply:
- safety:  emergency words were detected. The site shows fixed text and a "Call 911" button.
           This text is never written by the AI.
- no_info: the data does not contain the answer (or the AI is not connected yet).
- answer:  an answer written by Claude from the medicine data, with source cards.
"""

import base64
import json
import os
import re

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile
from pydantic import BaseModel, Field

from app.auth import optional_user
from app.db import query, query_one
from app.routes.medicines import alternatives, detail
from app.taxonomy import CONDITIONS, classes_lower

router = APIRouter(tags=["assistant"])

MODEL = os.environ.get("ANTHROPIC_MODEL", "claude-haiku-5-5")
UNDERSTAND_MODEL = os.environ.get("ASSISTANT_UNDERSTAND_MODEL", "claude-haiku-5-5")
NO_INFO = "NO_VERIFIED_INFO"
HISTORY_TURNS = 6      # earlier messages sent with each question, so follow-ups work
MAX_MEDICINES = 6      # medicines put in DATA for one answer

# Always an emergency, whatever the AI thinks: words about someone's life being in danger right now.
URGENT = re.compile(
    r"suicid|kill myself|end my life|want to die|can'?t breathe|cannot breathe|not breathing|chest pain|unconscious|"
    r"passed out|seizure|fitting|anaphyla|"
    r"انتحار|أقتل نفسي|أنهي حياتي|لا أستطيع التنفس|ما بقدر أتنفس|لا يتنفس|ألم في الصدر|فقد الوعي|مغمى عليه|تشنج|اختلاج",
    re.IGNORECASE,
)
# Used only when the AI can't judge (not connected or failed): better a false alarm than a missed one.
POSSIBLE = re.compile(
    r"overdos|took \d+|taken \d+|swallow|poison|faint|allergic reaction|swell|bleeding|"
    r"جرعة زائدة|ابتلع|بلع|تسمم|ضيق تنفس|إغماء|تحسس شديد|تورم|نزيف",
    re.IGNORECASE,
)

UNDERSTAND = """You prepare questions for the AI assistant of Pharmacy World, a medicine information website in Jordan.
Read the conversation and the new question. Answer with JSON only:
{"emergency": true/false,
 "question": "the new question rewritten so it makes sense on its own (resolve 'it', 'this', 'and for children?'), in the same language as the user",
 "medicines": ["every medicine brand or active ingredient the question is about, as the user wrote it (English or Arabic)"],
 "condition": "if the question asks what helps with a symptom or condition: that symptom in plain English (e.g. 'heartburn'), else null"}
"emergency" is true only if someone may be in danger now: took too much or the wrong medicine, poisoning, a severe allergic
reaction, trouble breathing, chest pain, fainting, seizures, heavy bleeding, or thoughts of self-harm. Asking ABOUT doses,
limits or side effects in general is not an emergency."""

SYSTEM = """You are the AI assistant on Pharmacy World, a medicine information website in Jordan.
Answer ONLY from the DATA given to you. Never use outside knowledge.
If the DATA does not contain what is needed to answer, reply with exactly: NO_VERIFIED_INFO
Rules:
- Reply in the same language as the question (Arabic or English). Plain, short, friendly sentences.
- Never give a personal dose. Only repeat dosing that is written in the DATA, and remind the person to follow their doctor or pharmacist.
- Never say that a combination is "safe" just because no interaction is listed.
- When asked what helps with a symptom: name only medicines in the DATA whose uses mention it, say which need a prescription,
  do not pick one for the person, and suggest asking their pharmacist which suits them.
- Prices are public prices in JOD.
- End your reply with one last line: SOURCES: followed by the ids of the medicines you used, comma separated."""


class Ask(BaseModel):
    question: str = Field(min_length=1, max_length=1000)
    medicine_id: int | None = None
    chat_id: int | None = None


def _client():
    key = os.environ.get("ANTHROPIC_API_KEY")
    if not key:
        return None
    import anthropic

    return anthropic.Anthropic(api_key=key)


def _medicine_facts(medicine_id: int) -> dict | None:
    try:
        med = detail(medicine_id)
    except HTTPException:
        return None
    alts = alternatives(medicine_id)
    return {
        "id": med["id"],
        "name": " ".join(x for x in (med["trade_name_en"], med["strength_text"]) if x),
        "name_ar": med.get("trade_name_ar"),
        "ingredients": med["ingredients"],
        "form": med["dosage_form"],
        "route": med["route"],
        "rx_or_otc": med["rx_status"],
        "status": med["status"],
        "manufacturer": med["manufacturer"],
        "country": med["country"],
        "therapeutic_class": med["therapeutic_class"],
        "packs": [
            {"pack": p["pack_size_text"], "public_price_jod": p["public_price"], "price_per_unit_jod": p["price_per_unit"]}
            for p in med["packs"]
        ],
        "clinical_sections": [
            {"section": s["section"], "text": s["content_en"], "text_ar": s["content_ar"], "reference": s["reference"],
             "last_updated": str(s["last_updated"])}
            for s in med["clinical_sections"]
        ],
        "same_medicine_other_manufacturers": [
            {"id": a["id"], "name": f"{a['trade_name_en']} {a['strength_text']}", "manufacturer": a["manufacturer"],
             "from_price_jod": a["from_price"], "price_per_unit_jod": a["price_per_unit"]}
            for a in alts["same_medicine"]
        ],
    }


# ---------- finding medicines ----------

def find_medicines(name: str, limit: int = 2) -> list[int]:
    """Medicines matching a brand or ingredient name the user wrote, in English or Arabic, with small typos.
    Medicines with leaflet text come first, because only they can answer most questions."""
    term = name.strip().lower()
    if len(term) < 2:
        return []
    rows = query(
        """SELECT p.id,
                  GREATEST(similarity(lower(p.trade_name_en), %(t)s), similarity(coalesce(p.trade_name_ar, ''), %(t)s),
                           COALESCE(MAX(GREATEST(similarity(lower(i.name_en), %(t)s), similarity(coalesce(i.name_ar, ''), %(t)s))), 0)
                  ) AS score,
                  EXISTS (SELECT 1 FROM clinical_sections c WHERE c.product_id = p.id) AS has_leaflet
           FROM products p
           LEFT JOIN product_ingredients pi ON pi.product_id = p.id
           LEFT JOIN ingredients i ON i.id = pi.ingredient_id
           WHERE lower(p.trade_name_en) = %(t)s OR p.trade_name_ar = %(t)s
              OR lower(p.trade_name_en) LIKE %(prefix)s OR p.trade_name_ar LIKE %(prefix)s
              OR similarity(lower(p.trade_name_en), %(t)s) > 0.45 OR similarity(coalesce(p.trade_name_ar, ''), %(t)s) > 0.45
              OR lower(i.name_en) = %(t)s OR i.name_ar = %(t)s
              OR similarity(lower(i.name_en), %(t)s) > 0.5 OR similarity(coalesce(i.name_ar, ''), %(t)s) > 0.5
           GROUP BY p.id
           ORDER BY score DESC, has_leaflet DESC, p.status = 'active' DESC, p.id
           LIMIT %(limit)s""",
        {"t": term, "prefix": term + "%", "limit": limit},
    )
    return [r["id"] for r in rows]


def medicines_for(condition: str, limit: int = 4) -> list[int]:
    """Medicines whose checked leaflet 'uses' text mentions the condition, or whose class belongs to that condition."""
    term = condition.strip().lower()
    if len(term) < 3:
        return []
    classes = [c for cond in CONDITIONS
               if term in (cond["name_en"].lower(), cond["slug"].replace("-", " ")) or cond["name_en"].lower() in term
               or term in cond["desc_en"].lower()
               for c in classes_lower(cond)]
    words = [w for w in re.findall(r"[a-z]{4,}", term)]
    rows = query(
        """SELECT p.id FROM products p
           JOIN clinical_sections c ON c.product_id = p.id AND c.section = 'uses'
           WHERE p.status = 'active'
             AND (lower(coalesce(p.therapeutic_class, '')) = ANY(%(classes)s)
                  OR lower(c.content_en) LIKE ANY(%(likes)s))
           ORDER BY p.rx_status = 'OTC' DESC, p.trade_name_en
           LIMIT %(limit)s""",
        {"classes": classes or [""], "likes": [f"%{w}%" for w in words] or ["%" + term + "%"], "limit": limit},
    )
    return [r["id"] for r in rows]


def _history(chat_id: int | None) -> list[dict]:
    """The last few messages of this chat, oldest first, as Claude messages."""
    if not chat_id:
        return []
    rows = query(
        """SELECT role, kind, content FROM (
               SELECT id, role, kind, content FROM chat_messages WHERE chat_id = %s ORDER BY id DESC LIMIT %s
           ) m ORDER BY id""",
        (chat_id, HISTORY_TURNS),
    )
    out = []
    for r in rows:
        text = r["content"] or {"safety": "[The emergency message was shown.]",
                                "no_info": "[No verified information was found.]"}.get(r["kind"], "")
        if text:
            out.append({"role": "assistant" if r["role"] == "assistant" else "user", "content": text})
    while out and out[0]["role"] != "user":  # Claude conversations must start with the user
        out.pop(0)
    return out


def _understand(client, question: str, history: list[dict], medicine: dict | None) -> dict | None:
    """One quick AI call: is it an emergency, what is really being asked, which medicines or condition.
    Returns None if the AI is not available or answers badly; the caller then falls back to simple rules."""
    context = "\n".join(f"{m['role'].upper()}: {m['content']}" for m in history)
    page = f"The user is on the page of: {medicine['name']}\n" if medicine else ""
    try:
        response = client.messages.create(
            model=UNDERSTAND_MODEL, max_tokens=300, system=UNDERSTAND,
            messages=[{"role": "user", "content": f"{page}CONVERSATION:\n{context or '(none)'}\n\nNEW QUESTION:\n{question}"}],
        )
        text = "".join(b.text for b in response.content if b.type == "text")
        data = json.loads(re.search(r"\{.*\}", text, re.DOTALL).group(0))
    except Exception:
        return None
    if not isinstance(data, dict):
        return None
    return {
        "emergency": data.get("emergency") is True,
        "question": str(data.get("question") or question).strip() or question,
        "medicines": [str(m) for m in (data.get("medicines") or []) if str(m).strip()][:4],
        "condition": (str(data["condition"]).strip() or None) if data.get("condition") else None,
    }


def _source(facts: dict) -> dict:
    refs = [s for s in facts["clinical_sections"] if s["reference"]]
    return {
        "medicine_id": facts["id"],
        "name": facts["name"],
        "reference": refs[0]["reference"] if refs else "Pharmacy World medicine data",
        "last_updated": refs[0]["last_updated"] if refs else None,
    }


def _answer(question: str, medicine_id: int | None, history: list[dict] | None = None) -> tuple[str, str, list]:
    history = history or []
    if URGENT.search(question):
        return "safety", "", []

    client = _client()
    if client is None:  # AI not connected: only the safety check can run
        return ("safety", "", []) if POSSIBLE.search(question) else ("no_info", "", [])

    current = _medicine_facts(medicine_id) if medicine_id else None
    understood = _understand(client, question, history, current)
    if understood is None:  # the quick AI step failed: simple rules instead
        if POSSIBLE.search(question):
            return "safety", "", []
        words = re.findall(r"[A-Za-z][A-Za-z\-]{2,}|[\u0600-\u06FF]{3,}", question)[:8]
        understood = {"emergency": False, "question": question, "medicines": words, "condition": None}
    if understood["emergency"]:
        return "safety", "", []

    ids: list[int] = []
    for name in understood["medicines"]:
        ids += [i for i in find_medicines(name) if i not in ids]
    if current and (not ids or medicine_id not in ids):
        ids.insert(0, medicine_id)  # the page's medicine is always included
    if understood["condition"]:
        ids += [i for i in medicines_for(understood["condition"]) if i not in ids]
    facts = [f for f in (_medicine_facts(i) for i in ids[:MAX_MEDICINES]) if f]
    if not facts:
        return "no_info", "", []

    response = client.messages.create(
        model=MODEL,
        max_tokens=700,
        system=SYSTEM,
        messages=history + [{
            "role": "user",
            "content": f"DATA:\n{json.dumps(facts, default=str, ensure_ascii=False)}\n\nQUESTION:\n{understood['question']}",
        }],
    )
    text = "".join(b.text for b in response.content if b.type == "text").strip()
    if not text or NO_INFO in text:
        return "no_info", "", []

    used = set()
    match = re.search(r"\n?SOURCES:\s*(.*)$", text, re.IGNORECASE)
    if match:
        used = {int(x) for x in re.findall(r"\d+", match.group(1))}
        text = text[: match.start()].strip()
    sources = [_source(f) for f in facts if f["id"] in used] or [_source(facts[0])]
    return "answer", text, sources


@router.post("/assistant/ask")
def ask(body: Ask, user=Depends(optional_user)):
    user_id = user["id"] if user else None
    if body.chat_id:
        chat = query_one("SELECT id, user_id FROM chats WHERE id = %s", (body.chat_id,))
        if not chat or (chat["user_id"] is not None and chat["user_id"] != user_id):
            raise HTTPException(404, "Chat not found")
        chat_id = chat["id"]
    else:
        chat_id = query_one(
            "INSERT INTO chats (user_id, product_id, title) VALUES (%s, %s, %s) RETURNING id",
            (user_id, body.medicine_id, body.question.strip()[:120]),
        )["id"]

    history = _history(chat_id) if body.chat_id else []
    kind, text, sources = _answer(body.question.strip(), body.medicine_id, history)
    query(
        "INSERT INTO chat_messages (chat_id, role, kind, content) VALUES (%s, 'user', 'question', %s) RETURNING id",
        (chat_id, body.question.strip()),
    )
    query(
        "INSERT INTO chat_messages (chat_id, role, kind, content, sources) VALUES (%s, 'assistant', %s, %s, %s) RETURNING id",
        (chat_id, kind, text, json.dumps(sources, default=str)),
    )
    return {"chat_id": chat_id, "kind": kind, "text": text, "sources": sources}


@router.post("/search/photo")
async def search_by_photo(image: UploadFile = File(...)):
    """Read medicine names from a photo of a pack or prescription. The photo is not stored."""
    client = _client()
    if client is None:
        raise HTTPException(503, "not_configured")
    data = await image.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(413, "too_large")
    media_type = image.content_type if image.content_type in ("image/jpeg", "image/png", "image/webp", "image/gif") else "image/jpeg"
    response = client.messages.create(
        model=MODEL,
        max_tokens=300,
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type, "data": base64.b64encode(data).decode()}},
                {"type": "text", "text": "List the medicine trade names (with strength if visible) written in this image, "
                                         "as a JSON array of strings. Only names you can read clearly. If none, return []."},
            ],
        }],
    )
    text = "".join(b.text for b in response.content if b.type == "text")
    match = re.search(r"\[.*\]", text, re.DOTALL)
    try:
        found = [str(x) for x in json.loads(match.group(0))][:5] if match else []
    except json.JSONDecodeError:
        found = []
    return {"found": found}
