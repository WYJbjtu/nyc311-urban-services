-- Per-acceptance-transaction typed staging. Never DROP/rebuild a shared staging table.
CREATE TEMP TABLE incoming ON COMMIT DROP AS
SELECT r.*, c.category_label, NULL::double precision AS lon, NULL::double precision AS lat
FROM service_requests r LEFT JOIN categories c USING(category_id) WITH NO DATA;
