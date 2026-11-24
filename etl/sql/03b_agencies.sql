-- Resolve source-scoped agency codes observed in staging.
INSERT INTO agencies (source_id, agency_code)
SELECT DISTINCT src.source_id, staging.agency_code
FROM stg.nyc311_clean AS staging
JOIN data_sources AS src ON src.source_key = %(source_key)s
WHERE staging.agency_code IS NOT NULL
ON CONFLICT DO NOTHING;
