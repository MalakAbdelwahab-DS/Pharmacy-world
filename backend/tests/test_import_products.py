"""Product sheet importer: reading, completeness, issues, and publishing only checked leaflets."""

from datetime import datetime

import pytest
from openpyxl import Workbook

from app.db import DATABASE_URL, query
from scripts.import_products import (LEAFLET_SECTIONS, PACK_COLUMNS, find_issues, load_db, read_leaflets,
                                     read_packs)

NAME = "Qwertyl Importtest"


def make_sheet(path, packs, leaflets):
    wb = Workbook()
    ws = wb.active
    ws.title = "Medicines and packs"
    headers = list(PACK_COLUMNS)
    ws.append([])
    ws.append(["Pharmacy World | Prefilled medicines and packs"])
    ws.append([])
    ws.append([])
    ws.append(headers)
    for p in packs:
        ws.append([p.get(h) for h in headers])
    lf = wb.create_sheet("Leaflet")
    lf_headers = ["Leaflet ID"] + list(LEAFLET_SECTIONS) + ["Leaflet Date"] + [f"{c} (AR)" for c in LEAFLET_SECTIONS] \
        + ["Checked By", "Checked At"]
    for _ in range(4):
        lf.append([])
    lf.append(lf_headers)
    for row in leaflets:
        lf.append([row.get(h) for h in lf_headers])
    wb.save(path)


def pack(**kw):
    base = {"Market": "Jordan", "Trade Name (EN)": NAME, "Ingredient 1": "PARACETAMOL", "Strength 1": "500 mg",
            "Dosage Form": "Tablet", "Pack Size": "20 tablets", "Manufacturer": "TEST LABS", "Currency": "JOD",
            "Therapeutic Class": "ANALGESICS", "AMS average JD per pack": 1.5, "AMS pack description": "TAB 500 MG 20`S"}
    base.update(kw)
    return base


@pytest.fixture
def sheet(tmp_path):
    path = tmp_path / "sheet.xlsx"
    make_sheet(
        path,
        packs=[
            pack(**{"Leaflet ID": "LF-T1", "Price": 1.27, "Price Date": "2026-12-01", "Rx / OTC": "OTC"}),
            pack(**{"Pack Size": "40 tablets", "Leaflet ID": "LF-T1", "Barcode": 6251234567890.0}),
            pack(**{"Strength 1": None, "Pack Size": "10 tablets"}),                    # no strength
            pack(**{"Ingredient 2": "CAFFEINE", "Pack Size": "30 tablets"}),          # combination, 1 strength
            pack(**{"Trade Name (EN)": "N/A"}),                                        # ignored
        ],
        leaflets=[
            {"Leaflet ID": "LF-T1", "Uses": "Pain and fever", "Uses (AR)": "الألم والحرارة", "Storage": "N/A",
             "Leaflet Date": "2025-03", "Checked By": "Dr. Test", "Checked At": datetime(2026, 12, 2)},
            {"Leaflet ID": "LF-T2", "Uses": "Not checked yet"},
        ],
    )
    return path


def test_read_packs(sheet):
    rows = read_packs(sheet)
    assert len(rows) == 4
    first = rows[0]
    assert first["strength"] == "500 mg" and first["price"] == 1.27 and first["rx_status"] == "OTC"
    assert rows[1]["barcode"] == "6251234567890"
    assert [r["complete"] for r in rows] == [True, True, False, False]


def test_issues(sheet):
    kinds = {i["kind"] for i in find_issues(read_packs(sheet), read_leaflets(sheet))}
    assert {"No strength", "Combination missing strength(s)", "Leaflet not used on any pack"} <= kinds


def test_load_publishes_only_checked_leaflets(sheet):
    rows, leaflets = read_packs(sheet), read_leaflets(sheet)
    try:
        load_db(rows, leaflets, DATABASE_URL)
        load_db(rows, leaflets, DATABASE_URL)  # running twice must not duplicate
        products = query("SELECT id FROM products WHERE trade_name_en = %s", (NAME,))
        assert len(products) == 1  # incomplete rows are held back
        pid = products[0]["id"]
        assert len(query("SELECT 1 FROM packs WHERE product_id = %s", (pid,))) == 2
        sections = query("SELECT section, content_ar, reference FROM clinical_sections WHERE product_id = %s", (pid,))
        assert [(s["section"], s["content_ar"]) for s in sections] == [("uses", "الألم والحرارة")]
        assert sections[0]["reference"] == "Patient leaflet (2025-03)"
        assert query("SELECT checked_by FROM leaflets WHERE id = 'LF-T2'")[0]["checked_by"] is None
    finally:
        import psycopg
        with psycopg.connect(DATABASE_URL) as conn:
            conn.execute("DELETE FROM products WHERE trade_name_en = %s", (NAME,))
            conn.execute("DELETE FROM leaflets WHERE id LIKE 'LF-T%%'")
            conn.execute("DELETE FROM manufacturers WHERE name = 'TEST LABS'")
