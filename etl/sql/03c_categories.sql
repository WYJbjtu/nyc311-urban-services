-- Exact first-level problem labels are dictionary rows, never harmonised.
INSERT INTO categories (category_label)
SELECT DISTINCT staging.category_label
FROM stg.nyc311_clean AS staging
WHERE staging.category_label IS NOT NULL
ON CONFLICT DO NOTHING;
