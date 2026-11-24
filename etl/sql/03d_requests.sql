-- Upsert the mutable request fact on the source-scoped key.
-- An older observation never overwrites a newer one, whatever the arrival order.
INSERT INTO service_requests (
    source_id, external_request_id, agency_code, reported_agency_name, category_id,
    category_detail, status, created_at, closed_at, resolution_action_updated_at,
    administrative_area, community_board, postal_code, submission_channel,
    position, source_row_updated_at, source_observed_at, mapping_version)
SELECT
    src.source_id,
    staging.external_request_id,
    staging.agency_code,
    staging.reported_agency_name,
    categories.category_id,
    staging.category_detail,
    staging.status,
    staging.created_at,
    staging.closed_at,
    staging.resolution_action_updated_at,
    staging.administrative_area,
    staging.community_board,
    staging.postal_code,
    staging.submission_channel,
    CASE
        WHEN staging.lon IS NULL THEN NULL
        ELSE ST_SetSRID(ST_MakePoint(staging.lon, staging.lat), 4326)::geography
    END,
    staging.source_row_updated_at,
    staging.source_observed_at,
    %(mapping_version)s
FROM pg_temp.incoming AS staging
JOIN data_sources AS src ON src.source_key = %(source_key)s
LEFT JOIN categories ON categories.category_label = staging.category_label
WHERE true -- only validated, locked, classified acceptances enter this relation
ON CONFLICT (source_id, external_request_id) DO UPDATE SET
    agency_code                  = EXCLUDED.agency_code,
    reported_agency_name         = EXCLUDED.reported_agency_name,
    category_id                  = EXCLUDED.category_id,
    category_detail              = EXCLUDED.category_detail,
    status                       = EXCLUDED.status,
    created_at                   = EXCLUDED.created_at,
    closed_at                    = EXCLUDED.closed_at,
    resolution_action_updated_at = EXCLUDED.resolution_action_updated_at,
    administrative_area          = EXCLUDED.administrative_area,
    community_board              = EXCLUDED.community_board,
    postal_code                  = EXCLUDED.postal_code,
    submission_channel           = EXCLUDED.submission_channel,
    position                     = EXCLUDED.position,
    source_row_updated_at        = EXCLUDED.source_row_updated_at,
    mapping_version              = EXCLUDED.mapping_version,
    source_observed_at           = EXCLUDED.source_observed_at,
    ingested_at                  = now()
WHERE EXCLUDED.source_observed_at > service_requests.source_observed_at;
