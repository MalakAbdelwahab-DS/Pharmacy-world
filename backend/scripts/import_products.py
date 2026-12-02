"""Import Dr. Sakher's product sheet ("Pharmacy World Product Sheets") and report what is missing.

Usage:
    python scripts/import_products.py sheet.xlsx                       # report only
    python scripts/import_products.py sheet.xlsx --db postgresql://...  # report + load

Reads two tabs:
- "Medicines and packs": one row per pack. Header on row 5, data from row 6.
- "Leaflet": one row per paper leaflet. Only rows with Checked By and Checked At are published
  to the website (clinical_sections); unchecked rows are stored but not shown.

Running it again updates rows instead of duplicating them, so the pharmacists can keep filling the
sheet and we re-import.

The sheet is prefilled from Jordan AMS (IQVIA) data. Keep the file and the report out of git:
both go in data/full/, which is ignored.
"""

import argparse
import csv
import re
from collections import Counter
from datetime import date, datetime
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
DEFAULT_OUT = ROOT / "data" / "full"

PACKS_TAB = "Medicines and packs"
LEAFLET_TAB = "Leaflet"
HEADER_ROW = 5  # Excel row of the column names; data starts on the next row

PACK_COLUMNS = {
    "Market": "market",
    "Trade Name (EN)": "trade_name_en",
    "Ingredient 1": "ing1", "Ingredient 2": "ing2", "Ingredient 3": "ing3", "Ingredient 4": "ing4",
    "Strength 1": "str1", "Strength 2": "str2", "Strength 3": "str3", "Strength 4": "str4",
    "Dosage Form": "dosage_form",
    "Release Type": "release_type",
    "Route": "route",
    "Pack Size": "pack_size",
    "Manufacturer": "manufacturer",
    "Country of Origin": "country",
    "Price": "price",
    "Currency": "currency",
    "VAT %": "vat_percent",
    "Price Date": "price_date",
    "Rx / OTC": "rx_status",
    "ATC Code": "atc_code",
    "Therapeutic Class": "therapeutic_class",
    "Barcode": "barcode",
    "Registration No.": "registration_no",
    "Status": "status",
    "Notes": "notes",
    "Leaflet ID": "leaflet_id",
    "AMS average JD per pack": "ams_avg_price",
    "AMS pack description": "ams_pack",
}

# Leaflet column -> clinical_sections.section
LEAFLET_SECTIONS = {
    "Uses": "uses",
    "Dosing": "dosage",
    "How to Take": "how_to_take",
    "Missed Dose": "missed_dose",
    "Overdose": "overdose",
    "Do Not Use If": "do_not_use_if",
    "Warnings": "warnings",
    "Pregnancy and Breastfeeding": "pregnancy",
    "Food, Drinks and Alcohol": "food_alcohol",
    "Driving": "driving",
    "Interactions": "interactions",
    "Side Effects": "side_effects",
    "Serious Side Effects": "serious_side_effects",
    "Storage": "storage",
}

# Columns the pharmacists still have to fill; reported as "empty".
REQUIRED = ["Ingredient 1", "Strength 1", "Dosage Form", "Route", "Pack Size", "Country of Origin", "Price",
            "VAT %", "Price Date", "Rx / OTC", "ATC Code", "Barcode", "Registration No.", "Status", "Leaflet ID"]

RX_VALUES = {"rx": "Rx", "otc": "OTC", "controlled": "Controlled"}
STATUS_VALUES = {"active": "active", "discontinued": "discontinued"}


# ---------- cleaning ----------

def clean(value):
    """Trim text; empty cells and 'N/A' become None."""
    if value is None or (isinstance(value, float) and pd.isna(value)):
        return None
    if isinstance(value, (datetime, date)):
        return value
    text = re.sub(r"\s+", " ", str(value)).strip()
    return None if text == "" or text.upper() == "N/A" else text


def number(value):
    value = clean(value)
    if value is None:
        return None
    try:
        return float(str(value).replace(",", ""))
    except ValueError:
        return None


def parse_date(value):
    value = clean(value)
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def barcode(value):
    if isinstance(value, float) and not pd.isna(value):
        value = f"{value:.0f}"  # Excel stores long digit strings as numbers
    value = clean(value)
    return None if value is None else re.sub(r"\s+", "", value)


def parse_pack(text):
    """'30 tablets' -> (30, 'tablets'); '5 amp * 2 ml' -> (5, 'amp')."""
    m = re.match(r"^\s*(\d+(?:\.\d+)?)\s*([A-Za-z]+)", text or "")
    return (float(m.group(1)), m.group(2).lower()) if m else (None, None)


def strength_text(strengths):
    """Strengths of all actives joined with ' + '; None when none is filled yet."""
    filled = [s for s in strengths if s]
    return " + ".join(filled) if filled else None


# ---------- reading ----------

def read_packs(path):
    df = pd.read_excel(path, sheet_name=PACKS_TAB, header=HEADER_ROW - 1, dtype=object)
    df = df[[c for c in PACK_COLUMNS if c in df.columns]]
    missing = [c for c in PACK_COLUMNS if c not in df.columns]
    if missing:
        raise SystemExit(f"Column(s) not found on '{PACKS_TAB}': {', '.join(missing)}")
    rows = []
    for i, rec in enumerate(df.to_dict("records")):
        excel_row = HEADER_ROW + 1 + i
        raw = {PACK_COLUMNS[k]: v for k, v in rec.items()}
        if clean(raw["trade_name_en"]) is None:
            continue
        r = {k: clean(v) for k, v in raw.items()}
        r["excel_row"] = excel_row
        r["raw_strengths"] = [raw[f"str{n}"] for n in range(1, 5)]
        r["ingredients"] = [r[f"ing{n}"] for n in range(1, 5) if r[f"ing{n}"]]
        r["strength"] = strength_text([r[f"str{n}"] for n in range(1, 5)])
        r["price"] = number(raw["price"])
        r["vat_percent"] = number(raw["vat_percent"])
        r["ams_avg_price"] = number(raw["ams_avg_price"])
        r["price_date"] = parse_date(raw["price_date"])
        r["barcode"] = barcode(raw["barcode"])
        r["rx_status"] = RX_VALUES.get((r["rx_status"] or "").lower())
        r["status"] = STATUS_VALUES.get((r["status"] or "").lower())
        r["currency"] = {"JD": "JOD"}.get(r["currency"], r["currency"]) or "JOD"
        r["market"] = r["market"] or "Jordan"
        n_str = sum(1 for n in range(1, 5) if r[f"str{n}"])
        # Only complete rows go to the website. Without a strength for every active, different strengths of the
        # same brand would merge into one medicine, and "same medicine" alternatives would be wrong.
        r["complete"] = bool(r["ingredients"]) and n_str == len(r["ingredients"]) and bool(r["dosage_form"]) \
            and bool(r["pack_size"])
        rows.append(r)
    return rows


def read_leaflets(path):
    try:
        df = pd.read_excel(path, sheet_name=LEAFLET_TAB, header=HEADER_ROW - 1, dtype=object)
    except ValueError:
        return []
    leaflets = []
    for i, rec in enumerate(df.to_dict("records")):
        lid = clean(rec.get("Leaflet ID"))
        if lid is None:
            continue
        fields = {}
        for col, key in LEAFLET_SECTIONS.items():
            en, ar = clean(rec.get(col)), clean(rec.get(f"{col} (AR)"))
            if en or ar:
                fields[key] = {"en": en, "ar": ar}
        checked_at = rec.get("Checked At")
        checked_at = checked_at if isinstance(checked_at, datetime) else None
        if checked_at is None and parse_date(rec.get("Checked At")):
            d = parse_date(rec.get("Checked At"))
            checked_at = datetime(d.year, d.month, d.day)
        leaflet_date = rec.get("Leaflet Date")
        if isinstance(leaflet_date, (datetime, date)):
            leaflet_date = leaflet_date.strftime("%Y-%m")
        leaflets.append({
            "id": lid,
            "excel_row": HEADER_ROW + 1 + i,
            "leaflet_date": clean(leaflet_date),
            "fields": fields,
            "checked_by": clean(rec.get("Checked By")),
            "checked_at": checked_at,
        })
    return leaflets


def product_key(r):
    return (r["trade_name_en"], r["strength"], r["dosage_form"], r["release_type"], r["manufacturer"])


# ---------- report ----------

def find_issues(rows, leaflets):
    """Every problem a pharmacist should fix, one line per row and problem."""
    issues = []

    def add(r, kind, detail=None):
        issues.append({"excel_row": r["excel_row"], "trade_name": r["trade_name_en"],
                       "pack": r["pack_size"] or r["ams_pack"], "kind": kind, "issue": detail or kind})

    seen = {}
    for r in rows:
        if not r["ingredients"]:
            add(r, "No ingredient")
        if not r["pack_size"]:
            add(r, "No pack size")
        n_ing = len(r["ingredients"])
        n_str = sum(1 for s in [r["str1"], r["str2"], r["str3"], r["str4"]] if s)
        if n_ing > 1 and n_str < n_ing:
            add(r, "Combination missing strength(s)", f"Combination with {n_ing} ingredients but {n_str} strength(s)")
        elif n_ing == 1 and n_str == 0:
            add(r, "No strength")
        if not r["dosage_form"]:
            add(r, "No dosage form")
        for s in r["raw_strengths"]:
            if isinstance(s, (int, float)) and not pd.isna(s):
                add(r, "Strength stored as a number", f"Strength stored as a number ({s}): set the column to Text and re-type it with its unit")
        if r["price"] is not None and r["price_date"] is None:
            add(r, "Price without a price date")
        key = product_key(r) + (r["pack_size"],)
        if not r["complete"]:
            continue
        if key in seen:
            add(r, "Duplicate row", f"Same name, strength, form, release type, manufacturer and pack as row {seen[key]}: only one is kept. If they differ (e.g. XR, Junior), fill Release Type or use the full trade name")
        else:
            seen[key] = r["excel_row"]

    pack_ids = {r["leaflet_id"] for r in rows if r["leaflet_id"]}
    leaflet_ids = {lf["id"] for lf in leaflets}
    for r in rows:
        if r["leaflet_id"] and r["leaflet_id"] not in leaflet_ids:
            add(r, "Leaflet ID missing on Leaflet tab", f"Leaflet ID {r['leaflet_id']} has no row on the Leaflet tab yet")
    for lf in leaflets:
        if lf["id"] not in pack_ids:
            issues.append({"excel_row": lf["excel_row"], "trade_name": "", "pack": "", "kind": "Leaflet not used on any pack",
                           "issue": f"Leaflet tab: {lf['id']} is not used on any pack row"})
    return issues


def build_report(rows, leaflets, issues):
    n = len(rows)
    lines = [
        "# Product sheet report", "",
        f"Pack rows: {n} · Brands: {len({r['trade_name_en'] for r in rows})} · Leaflets: {len(leaflets)} "
        f"({sum(1 for lf in leaflets if lf['checked_by'] and lf['checked_at'])} checked)", "",
        f"**Imported to the website: {sum(1 for r in rows if r['complete'])} pack rows.** "
        f"Held back until complete: {sum(1 for r in rows if not r['complete'])} "
        "(a row needs an ingredient, a strength for every ingredient, a dosage form and a pack size).", "",
        "## Empty cells per column", "", "| Column | Empty | Of | Filled |", "|---|---|---|---|",
    ]
    by_header = {v: k for k, v in PACK_COLUMNS.items()}
    for header in REQUIRED:
        col = next(k for k, v in by_header.items() if v == header)
        empty = sum(1 for r in rows if r.get(col) in (None, ""))
        lines.append(f"| {header} | {empty} | {n} | {100 * (n - empty) / n:.0f}% |" if n else f"| {header} | 0 | 0 | - |")
    lines.append("")

    counts = Counter(i["kind"] for i in issues)
    lines += ["## Problems to fix", "",
              "Full list with Excel row numbers: `issues.csv` (open it in Excel and filter by issue).", "",
              "| Problem | Rows |", "|---|---|"]
    lines += [f"| {k} | {v} |" for k, v in counts.most_common()]
    lines.append("")

    lines += ["## Not shown on the website", "",
              "- AMS average JD per pack: stored for internal use only; it is not a public price.",
              "- Leaflet text that has no Checked By and Checked At.", ""]
    return "\n".join(lines)


def write_issues_csv(issues, path):
    with open(path, "w", newline="", encoding="utf-8-sig") as f:  # utf-8-sig so Excel opens it correctly
        w = csv.DictWriter(f, fieldnames=["excel_row", "trade_name", "pack", "issue"], extrasaction="ignore")
        w.writeheader()
        w.writerows(sorted(issues, key=lambda i: i["excel_row"]))


# ---------- database ----------

def load_db(rows, leaflets, dsn):
    import psycopg
    from psycopg.types.json import Jsonb

    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        ingredient_ids, manufacturer_ids, product_ids = {}, {}, {}

        def ingredient(name):
            key = name.lower()
            if key not in ingredient_ids:
                cur.execute("SELECT id FROM ingredients WHERE lower(name_en) = %s", (key,))
                found = cur.fetchone()
                if not found:
                    cur.execute("INSERT INTO ingredients (name_en) VALUES (%s) RETURNING id", (name,))
                    found = cur.fetchone()
                ingredient_ids[key] = found[0]
            return ingredient_ids[key]

        def manufacturer(name, country):
            if name not in manufacturer_ids:
                cur.execute(
                    "INSERT INTO manufacturers (name, country) VALUES (%s, %s) "
                    "ON CONFLICT (name) DO UPDATE SET country = COALESCE(EXCLUDED.country, manufacturers.country) "
                    "RETURNING id",
                    (name, country),
                )
                manufacturer_ids[name] = cur.fetchone()[0]
            elif country:
                cur.execute("UPDATE manufacturers SET country = %s WHERE id = %s", (country, manufacturer_ids[name]))
            return manufacturer_ids[name]

        for r in rows:
            if not r["complete"]:
                continue
            key = product_key(r)
            m_id = manufacturer(r["manufacturer"], r["country"]) if r["manufacturer"] else None
            if key not in product_ids:
                # The sheet is the source of truth for these columns; Arabic names and priority are set elsewhere.
                cur.execute(
                    """INSERT INTO products (trade_name_en, strength_text, dosage_form, route, rx_status, atc_code,
                           therapeutic_class, registration_no, manufacturer_id, status, notes, market, release_type,
                           leaflet_id)
                       VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, COALESCE(%s, 'active'), %s, %s, %s, %s)
                       ON CONFLICT (trade_name_en, strength_text, dosage_form, release_type, manufacturer_id) DO UPDATE SET
                           route = EXCLUDED.route, rx_status = EXCLUDED.rx_status, atc_code = EXCLUDED.atc_code,
                           therapeutic_class = EXCLUDED.therapeutic_class, registration_no = EXCLUDED.registration_no,
                           status = EXCLUDED.status, notes = EXCLUDED.notes, market = EXCLUDED.market,
                           leaflet_id = EXCLUDED.leaflet_id, updated_at = now()
                       RETURNING id""",
                    (r["trade_name_en"], r["strength"], r["dosage_form"], r["route"], r["rx_status"], r["atc_code"],
                     r["therapeutic_class"], r["registration_no"], m_id, r["status"], r["notes"], r["market"],
                     r["release_type"], r["leaflet_id"]),
                )
                p_id = cur.fetchone()[0]
                product_ids[key] = p_id
                cur.execute("DELETE FROM product_ingredients WHERE product_id = %s", (p_id,))
                for pos, name in enumerate(dict.fromkeys(r["ingredients"])):
                    cur.execute("INSERT INTO product_ingredients VALUES (%s, %s, %s)", (p_id, ingredient(name), pos))
            p_id = product_ids[key]
            count, unit = parse_pack(r["pack_size"])
            cur.execute(
                """INSERT INTO packs (product_id, pack_size_text, unit_count, unit_name, public_price, currency,
                       vat_percent, price_date, barcode, ams_avg_price)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                   ON CONFLICT (product_id, pack_size_text) DO UPDATE SET
                       unit_count = EXCLUDED.unit_count, unit_name = EXCLUDED.unit_name,
                       public_price = EXCLUDED.public_price, currency = EXCLUDED.currency,
                       vat_percent = EXCLUDED.vat_percent,
                       price_date = EXCLUDED.price_date, barcode = EXCLUDED.barcode,
                       ams_avg_price = EXCLUDED.ams_avg_price""",
                (p_id, r["pack_size"], count, unit, r["price"], r["currency"],
                 r["vat_percent"], r["price_date"], r["barcode"],
                 r["ams_avg_price"]),
            )

        for lf in leaflets:
            cur.execute(
                """INSERT INTO leaflets (id, leaflet_date, fields, checked_by, checked_at) VALUES (%s, %s, %s, %s, %s)
                   ON CONFLICT (id) DO UPDATE SET leaflet_date = EXCLUDED.leaflet_date, fields = EXCLUDED.fields,
                       checked_by = EXCLUDED.checked_by, checked_at = EXCLUDED.checked_at, updated_at = now()""",
                (lf["id"], lf["leaflet_date"], Jsonb(lf["fields"]), lf["checked_by"], lf["checked_at"]),
            )
            if not (lf["checked_by"] and lf["checked_at"]):
                continue  # fail closed: nothing unchecked reaches the website or the AI assistant
            reference = f"Patient leaflet ({lf['leaflet_date']})" if lf["leaflet_date"] else "Patient leaflet"
            cur.execute("SELECT id FROM products WHERE leaflet_id = %s", (lf["id"],))
            for (p_id,) in cur.fetchall():
                for section, text in lf["fields"].items():
                    if not text["en"]:
                        continue
                    cur.execute(
                        """INSERT INTO clinical_sections (product_id, section, content_en, content_ar, reference,
                               last_updated) VALUES (%s, %s, %s, %s, %s, %s)
                           ON CONFLICT (product_id, section) DO UPDATE SET content_en = EXCLUDED.content_en,
                               content_ar = EXCLUDED.content_ar, reference = EXCLUDED.reference,
                               last_updated = EXCLUDED.last_updated""",
                        (p_id, section, text["en"], text["ar"], reference, lf["checked_at"].date()),
                    )
        conn.commit()
        return len(product_ids)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("xlsx")
    parser.add_argument("--db", help="PostgreSQL connection string; omit for report only")
    parser.add_argument("--out", default=str(DEFAULT_OUT), help="Folder for report.md and issues.csv")
    args = parser.parse_args()

    rows = read_packs(args.xlsx)
    leaflets = read_leaflets(args.xlsx)
    issues = find_issues(rows, leaflets)
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    (out / "report.md").write_text(build_report(rows, leaflets, issues), encoding="utf-8")
    write_issues_csv(issues, out / "issues.csv")
    print(f"{len(rows)} pack rows, {len(leaflets)} leaflets, {len(issues)} issues. Report in {out}")
    if args.db:
        n = load_db(rows, leaflets, args.db)
        print(f"Loaded {n} medicines.")


if __name__ == "__main__":
    main()
