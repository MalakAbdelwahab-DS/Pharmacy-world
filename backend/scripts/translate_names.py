"""Fill in Arabic names for brands, ingredients and manufacturers that do not have one yet.

Usage:
    python scripts/translate_names.py --db postgresql://...            # count only, no AI calls
    python scripts/translate_names.py --db postgresql://... --run      # transliterate and save
    python scripts/translate_names.py --db ... --run --limit 50        # try a small batch first

Each name is sent to the AI once: results are kept in the translations table and reused.
A manual translation (method 'manual') always wins and is never overwritten.
Needs ANTHROPIC_API_KEY for --run.
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.arabic import MODEL, transliterate  # noqa: E402

# kind -> (table, english column, arabic column)
TARGETS = {
    "brand": ("products", "trade_name_en", "trade_name_ar"),
    "ingredient": ("ingredients", "name_en", "name_ar"),
    "manufacturer": ("manufacturers", "name", "name_ar"),
}


def missing_names(cur, kind):
    table, en, ar = TARGETS[kind]
    cur.execute(f"SELECT DISTINCT {en} FROM {table} WHERE {ar} IS NULL ORDER BY {en}")
    return [r[0] for r in cur.fetchall()]


def known(cur, kind, names):
    """Saved translations for these names; manual ones first."""
    cur.execute(
        """SELECT DISTINCT ON (lower(source_en)) source_en, text_ar FROM translations
           WHERE kind = %s AND lower(source_en) = ANY(%s)
           ORDER BY lower(source_en), method = 'manual' DESC""",
        (kind, [n.lower() for n in names]),
    )
    return {r[0].lower(): r[1] for r in cur.fetchall()}


def apply(cur, kind):
    """Copy saved translations into the table's Arabic column. Returns rows updated."""
    table, en, ar = TARGETS[kind]
    cur.execute(
        f"""UPDATE {table} t SET {ar} = x.text_ar
            FROM (SELECT DISTINCT ON (lower(source_en)) source_en, text_ar FROM translations
                  WHERE kind = %s ORDER BY lower(source_en), method = 'manual' DESC) x
            WHERE lower(t.{en}) = lower(x.source_en) AND t.{ar} IS DISTINCT FROM x.text_ar""",
        (kind,),
    )
    return cur.rowcount


def run(dsn, kinds, do_run, limit=None, client=None, only=None):
    """only: optional set of English names to restrict to (used by tests)."""
    import psycopg

    summary = {}
    with psycopg.connect(dsn) as conn, conn.cursor() as cur:
        for kind in kinds:
            names = missing_names(cur, kind)
            if only is not None:
                names = [n for n in names if n in only]
            saved = known(cur, kind, names) if names else {}
            todo = [n for n in names if n.lower() not in saved]
            if limit:
                todo = todo[:limit]
            done, failed = {}, []
            if do_run and todo:
                done = transliterate(kind, todo, client=client)
                failed = [n for n in todo if n not in done]
                for en, ar in done.items():
                    cur.execute(
                        """INSERT INTO translations (kind, source_en, text_ar, method, model)
                           VALUES (%s, %s, %s, 'ai', %s) ON CONFLICT DO NOTHING""",
                        (kind, en, ar, MODEL),
                    )
            updated = apply(cur, kind) if do_run else 0
            summary[kind] = {"missing": len(names), "already_saved": len(saved), "to_translate": len(todo),
                             "translated": len(done), "failed": failed, "rows_updated": updated}
        conn.commit()
    return summary


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--db", required=True)
    parser.add_argument("--run", action="store_true", help="Call the AI and save; without it, only count")
    parser.add_argument("--kind", choices=list(TARGETS), action="append", help="Default: all three")
    parser.add_argument("--limit", type=int, help="At most this many new names per kind")
    args = parser.parse_args()

    summary = run(args.db, args.kind or list(TARGETS), args.run, args.limit)
    for kind, s in summary.items():
        print(f"{kind}: {s['missing']} without Arabic, {s['already_saved']} already translated, "
              f"{s['to_translate']} to translate" + (f", {s['translated']} done, {len(s['failed'])} failed, "
                                                     f"{s['rows_updated']} rows updated" if args.run else ""))
        for name in s["failed"][:20]:
            print(f"   failed: {name}")
    if not args.run:
        print("Count only. Add --run to translate (try --limit 50 first).")


if __name__ == "__main__":
    main()
