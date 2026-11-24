-- Counts describe current facts, not all staged observations. LEFT joins must preserve grain.
SELECT count(*) AS requests,
       count(DISTINCT (r.source_id,external_request_id)) AS keys,
       count(*) FILTER (WHERE external_request_id !~ '[^[:space:]]'
                           OR mapping_version !~ '[^[:space:]]') AS invalid_key,
       count(*) FILTER (WHERE s.source_id IS NULL
                           OR (r.agency_code IS NOT NULL AND a.agency_code IS NULL)
                           OR (r.category_id IS NOT NULL AND c.category_id IS NULL)) AS orphans,
       count(*) FILTER (WHERE position IS NULL) AS missing_point,
       count(*) FILTER (WHERE r.category_id IS NULL) AS missing_category,
       count(*) FILTER (WHERE r.agency_code IS NULL) AS missing_agency,
       count(*) FILTER (WHERE administrative_area IS NULL) AS missing_borough,
       count(*) FILTER (WHERE administrative_area='Unspecified') AS unspecified_borough,
       count(*) FILTER (WHERE status='Closed' AND closed_at IS NULL) AS closed_no_date,
       count(*) FILTER (WHERE status IS DISTINCT FROM 'Closed' AND closed_at IS NOT NULL) AS not_closed_dated,
       count(*) FILTER (WHERE closed_at<created_at) AS negative_duration,
       count(*) FILTER (WHERE created_at IS NULL) AS undated,
       count(DISTINCT r.agency_code) AS agencies, count(DISTINCT r.category_id) AS categories,
       min(created_at) AS first_created, max(created_at) AS last_created,
       max(source_observed_at) AS last_observed, max(ingested_at) AS last_accepted
FROM service_requests r
LEFT JOIN categories c USING(category_id)
LEFT JOIN data_sources s USING(source_id)
LEFT JOIN agencies a ON (a.source_id,a.agency_code)=(r.source_id,r.agency_code)
