# NYC 311 source profile — Member 1, Phase A

**Finding:** the published key is a good *candidate* for matching corrections within this feed. Neither close time, status, descriptor nor ZIP is a safe substitute for a related field. All counts below describe **this 5,000-row extract only**. This is a design study, not production ETL, a census, or a performance test.

## Verified publisher facts

- [NYC Open Data asset](https://data.cityofnewyork.us/d/erm2-nwe9): **311 Service Requests from 2020 to Present**, `erm2-nwe9`. Retrieved the [view metadata](https://data.cityofnewyork.us/api/views/erm2-nwe9.json) and sampled the [JSON API](https://data.cityofnewyork.us/resource/erm2-nwe9.json). Metadata attributes the data to 311 and lists the Office of Technology and Innovation (OTI). [2010–2019 is a separate asset](https://data.cityofnewyork.us/d/76ig-c548); it was not sampled.
- Snapshot read starting **2026-11-21 09:36:24 UTC**. View metadata `rowsUpdatedAt` = **2026-11-21 03:11:07 UTC**; `viewLastModified` = **2025-12-29 15:25:00 UTC**. These are dataset/view timestamps, not request timestamps. The feed refreshes daily; the dictionary describes an overnight update with a one-day buffer.
- The metadata-linked [2025 workbook](https://data.cityofnewyork.us/api/views/erm2-nwe9/files/c5cc6926-45bb-4af3-8aab-0ee6a29bcf4d?download=true) includes Dataset Information, Column Information, agency and HPD problem/detail examples and revision history. The split was by request creation date. `rowIdentifierColumnId` resolves to `unique_key`; the workbook explicitly distinguishes this public identifier from the SR number issued to a caller.
- One row describes a service request directed to an agency, **not** every inquiry, every municipal service incident, or every agency's own customer-service record. Counts measure reports, not underlying need. The publisher does not identify the customer, but incident addresses, points and narratives still merit minimization. The publisher says lists of expected values are **not exhaustive**. Agency Name can denote an office, acronym or full name. Channel attribution may be unreliable from March 2020 during pandemic call-handling changes.
- 44 ordinary columns plus four portal-computed region columns. Display labels *Problem (formerly Complaint Type)* and *Problem Detail (formerly Descriptor)* retain their old API names. Additional Details, Council District and Police Precinct are separate columns. See the [complete field inventory](source-field-mapping.md) for labels, API names, source types, meanings and proposed disposition. The workbook's display date format is not the API wire format.

## Reproduce the bounded observations

From the repo root: `uv run --locked python scripts/profile_nyc311.py`. Python standard library; read-only HTTPS, no token, DB or local raw files. Prints a JSON summary only after the queries complete; exits with an error on failed retrieval instead of substituting fixture data. [Saved aggregate result](profile-summary.json) includes the literal encoded GET URL and returned count for **every** window, per-field distinct counts and missing counts/percentages. Re-running reproduces the *rule*, not an immutable snapshot of a mutable feed.

Ten nonoverlapping 24-hour windows in source wall time, selected to vary year, season, day and start hour; deliberately includes DST transition dates and a holiday evening. Fixed windows (no offsets, random sampling or “latest 5,000”). For each start `s`, end `e = s + 1 calendar day` at the same hour:

~~~text
$select=*, `:@computed_region_f5dn_yrer`, `:@computed_region_yeji_bk3q`, `:@computed_region_sbqj_enih`, `:@computed_region_92fq_4b7q`
$where=created_date >= 's' AND created_date < 'e'
$order=created_date ASC, unique_key ASC
$limit=500
~~~

| Window start (inclusive; no UTC offset) | Returned | Window start (inclusive; no UTC offset) | Returned |
|---|---:|---|---:|
| 2020-02-12 08:00 | 500 | 2023-01-09 04:00 | 500 |
| 2020-08-22 18:00 | 500 | 2023-09-23 16:00 | 500 |
| 2021-03-14 01:00 | 500 | 2024-07-04 20:00 | 500 |
| 2021-11-07 00:00 | 500 | 2025-10-17 10:00 | 500 |
| 2022-05-18 12:00 | 500 | 2026-11-15 00:00 | 500 |

Chronological first 500 per window; the **text** key breaks creation-time ties. Not full days. Creation-time filtering **excludes null creation times**. No quotas by agency, problem or status: coverage was measured afterward. Demand spikes, time of day, month, holidays, DST windows and greater time for older cohorts to close skew the mix. A live sequence of requests is not transactionally consistent across windows. No population proportions, SLA estimates or full-source uniqueness claims follow.

## Observed structure, missingness and quality

Missing = omitted JSON property, JSON null, empty or whitespace-only string. Literal values such as `Unspecified` and `UNKNOWN` are **present**. Distinctness uses exact values; structured values are compared after canonical JSON serialization. A duplicate count is the number of surplus rows after the first, not the number of duplicate groups. Missing counts for **all 48 fields** are in the [field inventory](source-field-mapping.md) and summary. Zero event counters may be absent from the JSON.

| Indicator | Result in sample | Design consequence |
|---|---|---|
| Key / exact duplicate | 5,000 distinct nonblank keys, all digit strings; 0 excess keys, 0 excess identical full rows | Preserve text and leading zeros. Same ID in tomorrow's snapshot need not mean a new request. |
| Repetition | 15 agency codes; 125 problem labels; 373 detail labels; 262 distinct nonblank resolution texts among 4,865 present | Dictionaries are plausible for frequent filter/group keys. Repetition alone doesn't justify storing or normalizing narrative. |
| Coverage | NYPD 2,695; HPD 809; DOE 3; DCA 2. Noise - Residential 907, Illegal Parking 606, HEAT/HOT WATER 390 | Heavy skew; tiny subgroups aren't reliable performance or service-quality baselines. |
| Sparse fields | 18 missing descriptor (0.36%); 3,232 missing additional details (64.64%); 4,978 missing due date (99.56%); taxi company borough present twice | The hierarchy can stop at the first level. Don't require specialist program fields. |
| Vocabularies | `Assigned`, `Closed`, `In Progress`, `Open`, `Pending`, `Started`; channel `UNKNOWN` on 450. Borough missing on 10, `Unspecified` on 5 | Neither `Open` nor `Closed` covers all states. Avoid enums/mandatory five-borough checks; report unknown separately. |
| Format | All 4,890 present ZIPs are five ASCII digits; 110 missing. No returned field outside the view inventory | Sample fit is not a numeric type or permanent format guarantee. |

**Dependency checks** (complete pairs only; same spelling and case):

- 15 distinct `(agency, agency_name)` pairs for 15 codes and 15 names; no conflicting pair in either direction **here**. The publisher's office-name caveat argues against making code → one immutable name a constraint.
- 125 problems, 399 distinct nonblank `(problem, detail)` pairs. **80** problems had multiple details; **15** detail labels were reused across problems; `Banging/Pounding` under both residential and commercial noise is one example. “Depends on Problem” in the dictionary describes a vocabulary/context, **not** a scalar functional dependency in either direction.
- 128 `(problem, agency)` combinations for 125 problems; `Graffiti` appears with both DSNY and NYPD. Do not put a single agency FK on a category.
- 182 complete `(ZIP, borough)` combinations for 181 ZIPs. `10463` appears with both BRONX and MANHATTAN. Borough does not determine ZIP either. Do not fill one from the other.

## Time: current-state fields, not an event log

All present values of created (5,000), closed (4,889), agency action update (4,959) and due (22) parsed as `YYYY-MM-DDTHH:MM:SS.sss`, **without offset**. The metadata type is `calendar_date`; compare Socrata's [floating timestamp semantics](https://dev.socrata.com/docs/datatypes/timestamp.html). No confirmed offset/fold or city timezone rule in the metadata/dictionary inspected. An agency update is not necessarily a status change or a row revision watermark.

| Current status | Has close timestamp | Missing close timestamp |
|---|---:|---:|
| Closed | 4,882 | 10 |
| Open | 3 | 42 |
| In Progress | 0 | 55 |
| Pending | 2 | 3 |
| Assigned | 2 | 0 |
| Started | 0 | 1 |

On **all 4,889 timestamp pairs**, naive `closed − created` in hours: min −32.017, median 2.283, max 45,511.896. **3 negative**, **130 zero**, **85 >365 days** (a review threshold, not proof of error). These are diagnostics, not the application metric. Don't impose `closed_at >= created_at`, force status from a date, set missing durations to zero, or discard outliers silently. The [duration query contract](schema-design.md#application-query-contracts-for-member-3) defines a narrower cohort and denominators.

**Diagnostic assumption only:** if interpreted in `America/New_York`, 49 creation times and 232 close times land in a repeated fall-back hour; one close time lands in a nonexistent spring-forward interval. Even two unambiguous endpoints can straddle an offset change. A wall-clock difference is not necessarily elapsed time. No reopening, prior status or historical backlog can be established from this extract.

## Space: plausible points, not validated addresses

- 136 rows (2.72%) missing both coordinates, zero one-sided pairs, zero invalid complete pairs. 4,864 finite pairs within world bounds. Longitude range −74.252634…−73.707734, latitude 40.501203…40.909607 (rounded). None outside a **rough** diagnostic rectangle `[−74.30, −73.65] × [40.45, 40.95]`; that rectangle is not a city polygon or a rejection rule.
- 4,864 comparable GeoJSON `Point` values; `[longitude, latitude]` agreed with numeric fields within `1e-6` degrees per axis. 4,013 distinct points; repetition doesn't identify a building, parcel or stable place. Dictionary says decimal degrees; treating these as WGS84 for PostGIS is a **design assumption to confirm**, not a derived State Plane conversion.
- Cross-tabulated reported borough vs the portal's computed Borough Boundaries polygon ID on coordinate-valid rows: region `4` had MANHATTAN 1,007 and BRONX 2. Other nonmissing regions each had just one label. **Two minority-label cases**, not two proven errors. 4,863 comparable rows; one valid pair lacks a computed region. The portal IDs are not BBL borough codes. Boundary vintage, how edge points were assigned and which representation is authoritative remain unresolved. Do not rewrite borough from a point. No external polygon dataset was ingested.

## Evidence boundary

Verified facts above come from the named publisher documents. Observations come only from the ten bounded queries. CRS, handling of time offsets, vocabulary equivalence, acceptable cohort exclusions and privacy policy require review. The proposed transformations and constraints in the [schema](schema-design.md) are recommendations, **not** properties empirically proven for every NYC request or any other city.
