# ETL design — NYC 311 ingestion and cleaning

Member 2 owns `etl/`. The pipeline turns official NYC Open Data records
(`erm2-nwe9`) into the schema defined by migration `0001_nyc311_snapshot`.

## Layers

```
NYC Open Data API
    │  monthly pages, 50k rows per request, retries, resumable
    ▼
data/raw/nyc311/*.csv              (local only, gitignored)
    │  COPY, per-part manifest, fetch instant recorded
    ▼
raw.nyc311_raw                     (44 source columns as text + provenance)
    │  typed projection and quality flags
    ▼
stg.nyc311_clean
    │  dictionary resolution and upsert on (source_id, external_request_id)
    ▼
service_requests / agencies / categories / data_sources
```

## Mapping (retained fields)

| Source | Target | Rule |
| --- | --- | --- |
| `unique_key` | `external_request_id` | trimmed text, missing rejected |
| `created_date` / `closed_date` / `resolution_action_updated_date` | `created_at` / `closed_at` / `resolution_action_updated_at` | ISO text to floating wall time, no timezone conversion |
| `agency` | `agency_code` | trimmed, resolved via `(source_id, agency_code)` |
| `agency_name` | `reported_agency_name` | kept as reported, never replaces a reviewed display name |
| `complaint_type` | `categories.category_label` | exact label, no case folding or synonym merge |
| `descriptor` | `category_detail` | optional, kept as text |
| `status` | `status` | source vocabulary preserved |
| `borough` | `administrative_area` | `Unspecified` kept distinct from null |
| `community_board` | `community_board` | text, no code normalisation |
| `incident_zip` | `postal_code` | text, no integer cast |
| `open_data_channel_type` | `submission_channel` | `UNKNOWN` kept |
| `latitude` + `longitude` | `position geography(Point,4326)` | world bounds checked before construction; invalid → null |

Not retained by design: `descriptor_2`, addresses and cross streets, `city`,
`landmark`, `facility_type`, `due_date`, `resolution_description`,
`council_district`, `police_precinct`, `bbl`, state-plane coordinates, park,
vehicle, taxi and bridge fields, and the four computed region ids.

## Quality flags

`flag_missing_key`, `flag_dup_key`, `flag_bad_created`, `flag_bad_closed`,
`flag_bad_resolution`, `flag_bad_zip`, `flag_geo_invalid`, `flag_geo_outside_nyc`,
`flag_geo_mismatch`.

`flag_*` values never delete a request: they document what the loader saw.
Only rows without a source key are excluded from the fact table.

## Update precedence

Facts upsert on `(source_id, external_request_id)`. The update applies only when
the incoming `source_observed_at` is not older than the stored one, so replaying a
stale extract cannot overwrite a newer observation. `request_id` is preserved.

## Reference run

| Metric | Value |
| --- | ---: |
| Window | 2024-11-01 → 2026-11-21 |
| CSV parts | 168 (5.37 GB) |
| Raw rows | 7,828,661 |
| Loaded requests | 7,828,661 |
| Agencies / categories | 16 / 204 |
| Invalid coordinates (nulled) | 136,638 |

Reports: `etl/reports/etl_stats.json`, `etl/reports/dq_results.json`,
`etl/reports/data_quality_report.md`.
