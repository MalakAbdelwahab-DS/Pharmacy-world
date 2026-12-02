-- Arabic names. Nobody types Arabic by hand: names are transliterated by AI (or set manually by a
-- pharmacist) and every result is kept here, so a name is translated once and can be corrected.

ALTER TABLE manufacturers ADD COLUMN name_ar TEXT;

CREATE TABLE translations (
    id          SERIAL PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('brand', 'ingredient', 'manufacturer')),
    source_en   TEXT NOT NULL,
    text_ar     TEXT NOT NULL,
    method      TEXT NOT NULL CHECK (method IN ('ai', 'manual')),   -- manual always wins over ai
    model       TEXT,
    checked_by  TEXT,
    checked_at  TIMESTAMPTZ,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE UNIQUE INDEX idx_translations_source ON translations (kind, lower(source_en));
