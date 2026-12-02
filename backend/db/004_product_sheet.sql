-- Columns for Dr. Sakher's product sheet (Pharmacy World Product Sheets, Dec 2026).
-- The sheet is prefilled from Jordan AMS data, so strength and form can be empty until a pharmacist fills them.

ALTER TABLE products ALTER COLUMN strength_text DROP NOT NULL;
ALTER TABLE products ALTER COLUMN dosage_form DROP NOT NULL;

ALTER TABLE products DROP CONSTRAINT IF EXISTS products_rx_status_check;
ALTER TABLE products ADD CONSTRAINT products_rx_status_check CHECK (rx_status IN ('Rx', 'OTC', 'Controlled'));

ALTER TABLE products
    ADD COLUMN market        TEXT NOT NULL DEFAULT 'Jordan',
    ADD COLUMN release_type  TEXT,               -- Immediate, Extended-release, ...
    ADD COLUMN leaflet_id    TEXT;               -- links to leaflets.id, e.g. LF-000001

ALTER TABLE packs
    ADD COLUMN vat_percent     NUMERIC(5, 2),
    ADD COLUMN price_date      DATE,
    ADD COLUMN barcode         TEXT,             -- digits; several codes separated by ';'
    ADD COLUMN ams_avg_price   NUMERIC(10, 3);   -- AMS sales value / units. Internal only: never shown as a price.

-- One row per paper leaflet (sheet "Leaflet"). Only rows a pharmacist has checked are published
-- into clinical_sections by the importer.
CREATE TABLE leaflets (
    id            TEXT PRIMARY KEY,
    leaflet_date  TEXT,                          -- YYYY-MM as printed
    fields        JSONB NOT NULL DEFAULT '{}',   -- {"uses": {"en": ..., "ar": ...}, ...}
    checked_by    TEXT,
    checked_at    TIMESTAMPTZ,
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- XR and immediate-release tablets of the same strength are different medicines.
ALTER TABLE products DROP CONSTRAINT products_trade_name_en_strength_text_dosage_form_manufactur_key;
ALTER TABLE products ADD CONSTRAINT products_identity_key
    UNIQUE NULLS NOT DISTINCT (trade_name_en, strength_text, dosage_form, release_type, manufacturer_id);

-- Same view as 002, plus release_type at the end (used by "same medicine" alternatives).
CREATE OR REPLACE VIEW medicine_cards AS
SELECT p.id,
       p.trade_name_en,
       p.trade_name_ar,
       s.ingredients,
       s.signature,
       p.strength_text,
       p.dosage_form,
       p.route,
       p.rx_status,
       p.status,
       p.priority,
       p.priority IS NOT NULL AS sponsored,
       p.therapeutic_class,
       p.atc_code,
       m.name AS manufacturer,
       m.country,
       min(k.public_price) AS from_price,
       min(k.public_price / NULLIF(k.unit_count, 0)) AS price_per_unit,
       (array_agg(k.unit_name ORDER BY k.public_price / NULLIF(k.unit_count, 0)) FILTER (WHERE k.public_price IS NOT NULL))[1] AS unit_name,
       p.release_type
FROM products p
JOIN product_signatures s ON s.product_id = p.id
LEFT JOIN manufacturers m ON m.id = p.manufacturer_id
LEFT JOIN packs k ON k.product_id = p.id
GROUP BY p.id, s.ingredients, s.signature, m.name, m.country;

CREATE INDEX idx_products_leaflet ON products (leaflet_id);
CREATE INDEX idx_packs_barcode ON packs (barcode);
