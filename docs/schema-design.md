# Schema design brief — proposals, not DDL

The platform should answer the same lifecycle and location questions for multiple cities without assuming every source uses NYC's vocabulary. No tables, migrations, constraints or indexes are approved yet.

| Decision area | Candidate design and evidence needed |
| --- | --- |
| Universal request | Internal key; source; reported, updated and closed times; lifecycle state; service category; responding organization; optional location. Profile nullability, time zones, reopenings and negative durations before choosing types and constraints. |
| Source identity | Preserve the original identifier as text (NYC's `Unique Key`, not a global primary key). Test uniqueness within source across extracts and distinguish corrections from new events before defining an upsert key. |
| Normalization | Consider separate source, agency and category dimensions; keep low-value single-use attributes on the request or in a source extension. Measure cardinality, spelling changes, unmapped labels and join cost. Don't collapse distinct source categories prematurely. |
| Mapping | Member 2 should version a per-source field/label mapping, including timestamp and missing-value rules. Retain original labels, source key, mapping version and import provenance so rejected or remapped records can be traced. Avoid ingesting free text/precise addresses unless needed. |
| Spatial | NYC latitude/longitude could yield nullable PostGIS Point in EPSG:4326 (longitude first). Validate declared CRS, coordinate pairs, bounds and outliers; missing coordinates are not (0,0). Consider projected geometry or geography for distance in meters. Establish boundary dataset vintage before polygon joins. |
| Analytical workload | Counts by period/agency/type/borough; backlog at a date; median/time-to-close by category; map viewport and neighborhood counts. Define open/reopened and censored requests. Member 3 should compare plans for time/category filters, candidate B-tree and GiST indexes against representative distributions before adopting any indexes. |

**Review gate:** profile a small permitted sample, document coverage/duplicates/null rates and source drift, agree on metrics and privacy with the team, then have Member 1 propose the first ER diagram and Alembic revision. A sample can suggest a key, not prove uniqueness at scale.
