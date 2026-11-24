-- Typed projection of raw.nyc311_raw with explicit quality flags.
-- Rebuilt from raw on every run; the loader owns completeness, not this file.

BEGIN;

CREATE SCHEMA IF NOT EXISTS stg;

CREATE OR REPLACE FUNCTION stg.safe_ts(t text) RETURNS timestamp
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF t IS NULL OR btrim(t) = '' THEN RETURN NULL; END IF;
    RETURN replace(t, 'T', ' ')::timestamp;
EXCEPTION WHEN others THEN
    RETURN NULL;
END $$;

CREATE OR REPLACE FUNCTION stg.safe_f8(t text) RETURNS double precision
LANGUAGE plpgsql IMMUTABLE AS $$
BEGIN
    IF t IS NULL OR btrim(t) = '' THEN RETURN NULL; END IF;
    RETURN t::double precision;
EXCEPTION WHEN others THEN
    RETURN NULL;
END $$;

DROP TABLE IF EXISTS stg.nyc311_clean;
CREATE TABLE stg.nyc311_clean (
    source_file                   text,
    external_request_id           text,
    created_at                    timestamp,
    closed_at                     timestamp,
    resolution_action_updated_at  timestamp,
    agency_code                   text,
    reported_agency_name          text,
    category_label                text,
    category_detail               text,
    status                        text,
    administrative_area           text,
    community_board               text,
    postal_code                   text,
    submission_channel            text,
    lon                           double precision,
    lat                           double precision,
    flag_missing_key              boolean NOT NULL DEFAULT false,
    flag_bad_created              boolean NOT NULL DEFAULT false,
    flag_bad_closed               boolean NOT NULL DEFAULT false,
    flag_bad_resolution           boolean NOT NULL DEFAULT false,
    flag_bad_zip                  boolean NOT NULL DEFAULT false,
    flag_geo_invalid              boolean NOT NULL DEFAULT false,
    flag_geo_outside_nyc          boolean NOT NULL DEFAULT false,
    flag_geo_mismatch             boolean NOT NULL DEFAULT false,
    flag_dup_key                  boolean NOT NULL DEFAULT false,
    source_observed_at            timestamptz,
    raw_loaded_at                 timestamptz
);

INSERT INTO stg.nyc311_clean (
    source_file, external_request_id, created_at, closed_at, resolution_action_updated_at,
    agency_code, reported_agency_name, category_label, category_detail, status,
    administrative_area, community_board, postal_code, submission_channel,
    lon, lat,
    flag_missing_key, flag_bad_created, flag_bad_closed, flag_bad_resolution,
    flag_bad_zip, flag_geo_invalid, flag_geo_outside_nyc, flag_geo_mismatch,
    source_observed_at, raw_loaded_at)
WITH parsed AS (
    SELECT
        r._source_file,
        r._observed_at,
        r._loaded_at,
        NULLIF(btrim(r.unique_key), '')                          AS ext_id,
        stg.safe_ts(r.created_date)                              AS created_ts,
        stg.safe_ts(r.closed_date)                               AS closed_ts,
        stg.safe_ts(r.resolution_action_updated_date)            AS res_ts,
        NULLIF(btrim(r.agency), '')                              AS agency_code,
        NULLIF(btrim(r.agency_name), '')                         AS reported_name,
        NULLIF(btrim(r.complaint_type), '')                      AS category_label,
        NULLIF(btrim(r.descriptor), '')                          AS category_detail,
        NULLIF(btrim(r.status), '')                              AS status,
        NULLIF(btrim(r.borough), '')                             AS area,
        NULLIF(btrim(r.community_board), '')                     AS board,
        NULLIF(btrim(r.incident_zip), '')                        AS zip,
        NULLIF(btrim(r.open_data_channel_type), '')              AS channel,
        stg.safe_f8(r.longitude)                                 AS lon,
        stg.safe_f8(r.latitude)                                  AS lat,
        NULLIF(btrim(r.created_date), '') IS NOT NULL            AS has_created_text,
        NULLIF(btrim(r.closed_date), '') IS NOT NULL             AS has_closed_text,
        NULLIF(btrim(r.resolution_action_updated_date), '') IS NOT NULL AS has_res_text,
        r.location                                               AS location_text
    FROM raw.nyc311_raw r
)
SELECT
    _source_file, ext_id, created_ts, closed_ts, res_ts,
    agency_code, reported_name, category_label, category_detail, status,
    area, board, zip, channel,
    lon, lat,
    ext_id IS NULL,
    has_created_text AND created_ts IS NULL,
    has_closed_text AND closed_ts IS NULL,
    has_res_text AND res_ts IS NULL,
    zip IS NOT NULL AND zip !~ '^[0-9]{5}$',
    lon IS NULL OR lat IS NULL OR lon NOT BETWEEN -180 AND 180 OR lat NOT BETWEEN -90 AND 90,
    lon IS NOT NULL AND lat IS NOT NULL
        AND (lon NOT BETWEEN -74.30 AND -73.60 OR lat NOT BETWEEN 40.40 AND 41.00),
    lon IS NOT NULL AND lat IS NOT NULL AND location_text ~ 'POINT \('
        AND (abs((regexp_match(location_text,
                 'POINT \(\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s*\)'))[1]::double precision - lon) > 1e-6
          OR abs((regexp_match(location_text,
                 'POINT \(\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s*\)'))[2]::double precision - lat) > 1e-6),
    _observed_at,
    _loaded_at
FROM parsed;

-- Duplicate request ids inside one extract are flagged, not silently merged.
UPDATE stg.nyc311_clean s
SET flag_dup_key = true
FROM (
    SELECT ctid,
           row_number() OVER (
               PARTITION BY external_request_id
               ORDER BY created_at DESC NULLS LAST, raw_loaded_at DESC
           ) AS rn
    FROM stg.nyc311_clean
    WHERE external_request_id IS NOT NULL
) ranked
WHERE s.ctid = ranked.ctid AND ranked.rn > 1;

COMMIT;
