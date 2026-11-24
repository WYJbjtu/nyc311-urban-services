-- Register the NYC feed if the migration has not seeded it yet.
INSERT INTO data_sources (source_key, dataset_url)
VALUES (%(source_key)s, %(dataset_url)s)
ON CONFLICT (source_key) DO NOTHING;
