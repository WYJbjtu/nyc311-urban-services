# NYC source-field contract — revision `0001_nyc311_snapshot`

Inventory from the [official metadata](https://data.cityofnewyork.us/api/views/erm2-nwe9.json), read 2026-11-21. Labels and `dataTypeName` are the publisher's; meanings below are condensed descriptions, not new guarantees. [Sample profile and missingness definition](data-profiling.md); [machine-readable counts](profile-summary.json). The missing column is **n / % of 5,000**, not a source NOT NULL declaration.

Targets without a prefix belong to `service_requests`. `?` = nullable PostgreSQL target; `!` = required. `timestamp` below always means **without time zone**. `—` = deliberately not retained, so target type/nullability do not apply. A missing optional value never causes an invented coordinate, label, date or dimension row. Keep literal labels as published (no automatic spell correction, uppercasing, synonym merge or truncation); flag unexpected input. Normalize empty/whitespace-only values to missing. Treat a padded/noncanonical identifier as an exception before matching, not an invitation to change identity.

| Official display label | API field | Source type | Publisher meaning / caveat | Missing n / % | Implemented target type / loader contract |
|---|---|---|---|---:|---|
| Unique Key | `unique_key` | text | Unique public SR identifier (not caller's confirmation number) | 0 / 0 | `external_request_id text !`; preserve as text exactly, reject missing, scope to source |
| Created Date | `created_date` | calendar_date | SR creation time | 0 / 0 | `created_at timestamp ?`; selected on this field, so sample can't test absence |
| Closed Date | `closed_date` | calendar_date | Agency closure time | 111 / 2.22 | `closed_at timestamp ?`; not proof of current closed state |
| Agency | `agency` | text | Responding agency acronym | 0 / 0 | `agency_code text ?`; resolve `(source_id, agency_code)` to the `agencies` composite PK. No code ⇒ no dimension row |
| Agency Name | `agency_name` | text | Full name (also potentially office or acronym) | 0 / 0 | `reported_agency_name text ?`; retain even without a code. Not the optional reviewed `agencies.display_name` |
| Problem (formerly Complaint Type) | `complaint_type` | text | First-level agency-defined topic; additions possible | 0 / 0 | `categories.category_label text !` if present; else `category_id` null |
| Problem Detail (formerly Descriptor) | `descriptor` | text | Optional further detail in context of a Problem | 18 / 0.36 | `category_detail text ?`; interpret with category, no global detail code |
| Additional Details | `descriptor_2` | text | Third level only for some problems | 3232 / 64.64 | —; defer third-level breakdown, not a substitute for missing detail |
| Location Type | `location_type` | text | Kind of location used in address information | 659 / 13.18 | —; no location-type filter in agreed design workload |
| Incident Zip | `incident_zip` | text | Incident postal code from geovalidation or submitter | 110 / 2.20 | `postal_code text ?`; no integer cast or borough derivation |
| Incident Address | `incident_address` | text | Submitted incident address / house number | 234 / 4.68 | —; minimize precise address data |
| Street Name | `street_name` | text | Incident street | 235 / 4.70 | —; not needed for geographic search |
| Cross Street 1 | `cross_street_1` | text | First cross street at validated incident location | 1208 / 24.16 | —; no block address retained |
| Cross Street 2 | `cross_street_2` | text | Second cross street | 1211 / 24.22 | —; same |
| Intersection Street 1 | `intersection_street_1` | text | First intersecting street | 1446 / 28.92 | —; no corner address retained |
| Intersection Street 2 | `intersection_street_2` | text | Second intersecting street | 1449 / 28.98 | —; same |
| Address Type | `address_type` | text | Type of incident location information available | 943 / 18.86 | —; not needed to resolve a request |
| City | `city` | text | Geovalidated city; can be borough or neighborhood in NYC | 323 / 6.46 | —; **not** a municipality/tenant key |
| Landmark | `landmark` | text | Landmark name if location identified that way | 1870 / 37.40 | —; avoid precise location text |
| Facility Type | `facility_type` | text | Kind of city facility associated with SR | 4648 / 92.96 | —; no facility entity needed |
| Status | `status` | text | Current submitted SR status | 0 / 0 | `status text ?`; preserve vocabulary; no event time implied |
| Due Date | `due_date` | calendar_date | Expected agency update based on problem and internal SLA | 4978 / 99.56 | —; sparse and **not** a promised close time |
| Resolution Description | `resolution_description` | text | Last agency action; may describe future steps | 135 / 2.70 | —; narrative not required for duration, defer privacy review |
| Resolution Action Updated Date | `resolution_action_updated_date` | calendar_date | Last responding-agency update | 41 / 0.82 | `resolution_action_updated_at timestamp ?`; not a general feed update clock |
| Community Board | `community_board` | text | Geovalidated NYC community board | 10 / 0.20 | `community_board text ?`; NYC-specific drill-down, keep codes/labels intact |
| Council District | `council_district` | text | City Council district containing incident | 156 / 3.12 | —; distinct NYC geography, no current query |
| Police Precinct | `police_precinct` | text | NYPD precinct containing incident | 0 / 0 | —; distinct from portal polygon ID |
| BBL | `bbl` | text | NYC Borough–Block–Lot parcel identifier | 619 / 12.38 | —; not a universal site ID, no parcel analytics |
| Borough | `borough` | text | Reported borough confirmed by geovalidation | 10 / 0.20 | `administrative_area text ?`; meaning here is **NYC borough**; keep `Unspecified` distinct from null |
| X Coordinate (State Plane) | `x_coordinate_state_plane` | number | Validated incident easting in State Plane | 136 / 2.72 | —; never interpret as longitude |
| Y Coordinate (State Plane) | `y_coordinate_state_plane` | number | Validated incident northing in State Plane | 136 / 2.72 | —; no reprojection without zone/datum/units |
| Open Data Channel Type | `open_data_channel_type` | text | How SR was submitted; attribution caveat in workbook | 0 / 0 | `submission_channel text ?`; `UNKNOWN` is a reported value |
| Park Facility Name | `park_facility_name` | text | Name if incident concerns a Parks facility | 0 / 0 | —; present text does not prove a park incident |
| Park Borough | `park_borough` | text | Incident borough for Parks facility | 10 / 0.20 | —; not a fallback for incident borough |
| Vehicle Type | `vehicle_type` | text | Type of TLC vehicle for taxi incidents | 4942 / 98.84 | —; program-specific |
| Taxi Company Borough | `taxi_company_borough` | text | Borough of taxi company | 4998 / 99.96 | —; not incident borough |
| Taxi Pick Up Location | `taxi_pick_up_location` | text | Pickup location for taxi incident | 4946 / 98.92 | —; location minimization |
| Bridge Highway Name | `bridge_highway_name` | text | Named bridge/highway | 4969 / 99.38 | —; specialist roadway attributes deferred |
| Bridge Highway Direction | `bridge_highway_direction` | text | Direction where roadway issue occurred | 4979 / 99.58 | —; same |
| Road Ramp | `road_ramp` | text | Road vs ramp for roadway issue | 4987 / 99.74 | —; same |
| Bridge Highway Segment | `bridge_highway_segment` | text | Section of bridge/highway | 4969 / 99.38 | —; same |
| Latitude | `latitude` | number | Incident latitude in decimal degrees | 136 / 2.72 | `position geography(Point,4326) ?`; y, validate pair before constructing |
| Longitude | `longitude` | number | Incident longitude in decimal degrees | 136 / 2.72 | Same single `position`; x first, no stored duplicate lon/lat columns |
| Location | `location` | point | Combined geographic coordinates | 136 / 2.72 | Cross-check GeoJSON Point against pair; not a second stored geometry |
| Community Districts | `:@computed_region_f5dn_yrer` | number | Portal polygon containing Location, for mapping | 137 / 2.74 | —; not the Community Board text code |
| Borough Boundaries | `:@computed_region_yeji_bk3q` | number | Portal borough polygon containing Location | 137 / 2.74 | —; profile cross-tab only, not borough truth |
| Police Precincts | `:@computed_region_sbqj_enih` | number | Portal police polygon containing Location | 137 / 2.74 | —; not a persistent precinct identifier |
| City Council Districts | `:@computed_region_92fq_4b7q` | number | Portal council polygon containing Location | 137 / 2.74 | —; not a persistent council district identifier |

**System field outside the 48-column inventory:** Socrata `:updated_at` → nullable `source_row_updated_at timestamptz` (only a valid offset-bearing portal instant). This is neither an agency action date nor proof of a semantic change. See the [bounded probe and refresh policy](schema-handoff.md).

**Locally assigned, not source fields:** internal identity keys; `source_id` for the registered feed; `data_sources.source_key` and `dataset_url` seeded once. `agencies.display_name` is an optional reviewed code-level label, not automatically derived from the last name seen. `source_observed_at timestamptz !` is the original extraction instant, `ingested_at timestamptz !` the accepted database write, and `mapping_version text !` the reviewed transformation spec. No bulk source JSON, raw addresses, status timeline or authoritative timezone is implied. See [review decisions and hypothetical field mappings](schema-review.md).
