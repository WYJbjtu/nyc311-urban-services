# Data coverage, acquisition and attribution

**A clone can build and run source tests without the research data.** The integrated application needs an accepted, compatible store. `./init-local` installs dependencies only. The repository contains no full research store, and there is no public one-command bootstrap for all providers.

## What the research installation could query

These dates describe the local editions inspected in December 2026. Use Data Status and the source-specific receipts for any other installation. Dates follow the source calendar. A first and last date do not establish continuous coverage or finality.

| Source | Observed scope | Interpretation |
| --- | --- | --- |
| [NYC 311](https://data.cityofnewyork.us/d/erm2-nwe9) | 7,559,695 requests created Jan 1, 2025 through Dec 22, 2026, complete through Dec 21 | New York creation date. The last day is provisional. Closure metrics use their own eligibility rules. A reported district can differ from a polygon assignment. |
| NYC HPD [violations](https://data.cityofnewyork.us/d/wvxf-dwi5) and [buildings](https://data.cityofnewyork.us/d/kj4p-ruqc) | Notices issued Jan 2, 2025 through Dec 21, 2026, complete through Nov 30. Separate inventory snapshot | The building count describes one inventory date. Historical rates using that denominator require care. |
| American Community Survey (ACS) | 2025 one-year estimates for NYC and counties. 2020–24 five-year estimates include 2,327 tracts and a local tabulation-area crosswalk | Report survey vintage and 90% margins of error. Small-area figures represent the five-year period. |
| Weather | From Jan 2025. Daily station records through Dec 12, 2026, county estimates through Dec 19 and selected hourly instruments through Dec 22 | County grids are preliminary after November. Coverage varies by instrument and variable. A nearby station can be outside NYC. |
| Rental indicators | StreetEasy and Zillow Research monthly series, Jan 2025 through Nov 2026, with gaps | Asking rents, inventory, discounts and the Zillow Observed Rent Index measure different things. Provider neighborhoods, ZIPs and Census ZIP Code Tabulation Areas (ZCTAs) have different boundaries. Local processing only. |
| HUD standards | FY2026 Small Area Fair Market Rents and revised FY2025 plus FY2026 New York metro Fair Market Rents, ending Sep 30, 2026 | Reference standards with effective periods. They cannot establish current asking rents or an individual's benefit. |
| Scheduled transit | 12 GTFS archives in the Dec 23, 2026 build. Common service span Dec 22, 2026 to Jan 2, 2027. Individual calendars vary. | Regular or supplemented subway and Staten Island Railway, six bus feeds, Long Island Rail Road, Metro-North east of the Hudson, Staten Island Ferry and NYC Ferry. Check service-day exceptions. No PATH or NJ Transit network. |
| Historical transit | 12 New York State tables from Jan 2025. Monthly series through Nov 2026, daily through Dec 21, hourly subway and bus aggregates through Dec 10 and 15 respectively | Official totals, estimated demand, delays and on-time performance have different populations. January-to-date comparisons need intersecting periods. |
| On-demand services | MTA trip updates, alerts and equipment status, optional Bus Time, [subway](https://data.ny.gov/d/y2qv-fytt) [origin–destination](https://data.ny.gov/d/28vm-gjqr) estimates for requested station pairs and completed months from 2025 | Availability depends on provider response and freshness. A representative week is an estimate. No replay archive of live feeds is included. |

## Starting with a private store

1. Follow the [README](../../README.md) to install dependencies. Use only a trusted backup you are entitled to possess and process. Check free space for the extracted store as well as the archive. Backups can contain private usage records, commercial inputs and a compiled route solver. Verify provenance and platform compatibility independently of checksums.
2. Place the complete backup set under the clone's `.local/backups/` with owner-only access. Retain the manifest digest separately. Choose a new target name. Keep the application and other writers stopped during selection.

   ```bash
   unset CITYQUERY_DATA_DIR
   read -r -p 'Trusted manifest SHA-256 ' digest
   ./restore-local "$digest" --target recovered1
   ./data-local select recovered1
   bash scripts/research.sh db
   bash scripts/research.sh data-status
   ```

3. Start only after the checks succeed and the server environment is configured. Restoration verifies the new store before selection and leaves the old files in place. No course PostgreSQL restore is needed. The default data root is `.local/`. Selection uses `.local/stores/<name>/`. An explicit `CITYQUERY_DATA_DIR` takes priority and must remain under the project's real `.local/` tree without symlinks.

The [startup checks](../../scripts/local_check.py) verify the 311 DuckDB image, all 11 catalogue entries **including the two commercial sources**, geographic indexes, static network and history. Leaving out an inaccessible provider can prevent startup. Without an authorized complete store, use source tests and individual builders within their permitted scope. Do not fabricate receipts or substitute the academic database.

## Rebuilding and refreshing

The following is a dependency guide for maintainers. A provider may revise or withdraw an upstream file. Builders pin specific source schemas, checksums and date ranges. Changed inputs require fresh review. The paths below are relative to the selected store.

| Workstream | Source code and prerequisites |
| --- | --- |
| Survey and boundaries | [ACS five-year loader](../../scripts/acs.py) and [geographic checks](../../scripts/acs_geography.py) prepare `ai/acs` and `ai/acs-geo` using Census tables, NYC Department of City Planning (DCP) 25D polygons and tract equivalencies. The `acs` maintenance job updates the separate annual store. |
| Public geography | [Discovery](../../scripts/public_discovery.py), [street names](../../scripts/public_streets.py), [resolver boundaries](../../scripts/geosearch_boundaries.py) and [rental geography](../../scripts/rent_geo.py) use reviewed public directories and boundary references. [City](../../scripts/atlas_geometry.py) and [regional](../../scripts/regional_geometry.py) builders prepare `atlas/base`. Regional processing also needs the pedestrian extract. |
| 311 | [Capture](../../scripts/capture311.py), [normalization and reconciliation](../../scripts/build311.py), [spatial assignment](../../scripts/spatial311.py) and [verification](../../scripts/refresh311.py) produce `phase2e/311`. **The first build requires the exact, separately retained [legacy comparison](../../scripts/legacy311.py) in addition to the DCP files.** A new download alone cannot replace that historical snapshot. Later builds compare with the previous edition. |
| Housing and weather | [HPD](../../scripts/refresh_hpd.py) checks both sources together. [Weather](../../scripts/refresh_weather.py) pairs station and supplemental stores. [HUD ZIP](../../scripts/safmr.py) and [metro](../../scripts/metro_fmr.py) standards have pinned vintages. [Market maintenance](../../scripts/refresh_market.py) expects existing accepted inputs and receipts. |
| Transportation | [Static feeds](../../scripts/transit_sources.py), [pedestrian graph](../../scripts/transit_walk.py) and [network build](../../scripts/transit_build.py) require geography, locked development dependencies including osmium and a C++20 compiler (`g++`). [History](../../scripts/transit_history_sources.py) has its own edition and update schedule. |

**Before any network operation**, confirm current permissions, date scope, transfer limits, local capacity and retention rules. Each bulk 311 run requires an explicit acquisition budget, including retries. The 311 code limits the window to 2025–26 and checks at least 3,500 MiB available memory and 3,000 bytes per record plus 10 GiB disk headroom. Its transfer estimate is not a hard byte cap. Static transit and history check for 6 GiB and 2 GiB free respectively. Allow additional space for retained editions. Stop on a budget, capacity, access or validation failure.

With a compatible store, run the following offline to check a single source and inspect editions.

```bash
bash scripts/research.sh verify-data transit-history
bash scripts/research.sh data-status --json
```

The [maintenance dispatcher](../../scripts/research_data.py) accepts `311`, `hpd`, `weather`, `acs`, `market`, `transit` and `transit-history`. Specify one source. Omitting the source can run every job. For example, after authorization, `bash scripts/research.sh check-data transit-history` contacts the provider. Replacing `check-data` with `refresh-data` can download, validate and activate a new edition. `resume-data` can also start a new acquisition. `rollback-data` needs a valid prior edition. Jobs share a maintenance lock, but changes across providers are independent. After a change, verify again, restart the service and check the served dates. Keep logs and receipts private.

## Attribution and distribution boundaries

* **NYC and New York State.** Credit the source agencies under [NYC Open Data](https://opendata.cityofnewyork.us/overview/), the [City terms](https://www.nyc.gov/main/terms-of-use) and [Open NY terms](https://data.ny.gov/d/77gx-ii52). The reviewed [public landmarks](../../backend/app/ai/public_landmarks.json) and [adjacent districts](../../backend/app/ai/public_sides.json) use [OTI CommonPlace](https://data.cityofnewyork.us/d/t95h-5fsr), [DOT plazas](https://data.cityofnewyork.us/d/5dck-9m6g), [MTA station complexes](https://data.ny.gov/d/5f5g-n3cz), [NYC Parks](https://data.cityofnewyork.us/d/enfh-gkve), the [National Park Service Liberty Island reference](https://www.nps.gov/stli/planyourvisit/conditions.htm) and DCP 25D. See the [boundary and landmark register](../map-data-sources.md) for the generalized DCP asset and original map credits. Separate indexes use [facilities](https://data.cityofnewyork.us/d/ji82-xba5), [streets](https://data.cityofnewyork.us/d/inkn-q76z), [buildings](https://data.cityofnewyork.us/d/5zhs-2jue) and [ZCTAs](https://data.cityofnewyork.us/d/35j5-n34v). Keep precise request locations, extracts and private queries out of shared artifacts.
* **US federal sources.** Cite the [US Census Bureau](https://www.census.gov/about/policies/citation.html) for ACS and TIGER/Line inputs and [HUD PD&R](https://www.huduser.gov/portal/datasets/fmr.html) for rent standards. Identify the table, geography, vintage and access date. Use Census data for statistical purposes only. CityQuery is responsible for its derived estimates.
* **Weather.** Credit Menne et al. (2012), NOAA NCEI [GHCN-Daily v3](https://doi.org/10.7289/V5D21VHZ), and Durre et al. (2022), NOAA NCEI [nClimGrid-Daily v1](https://doi.org/10.25921/c4gt-r169), NYC-area station and county subsets for 2025–26 accessed in December 2026. Also credit [NOAA CO-OPS](https://tidesandcurrents.noaa.gov/disclaimers.html) and the [Iowa Environmental Mesonet, Iowa State University](https://mesonet.agron.iastate.edu/disclaimer.php). Retain quality flags, provisional status and each product's citation with analyses.
* **StreetEasy and Zillow Research. Data Provided by Zillow Group.** Review the [StreetEasy dashboard](https://streeteasy.com/blog/data-dashboard/), [Zillow Research](https://www.zillow.com/research/data/) and [applicable terms](https://www.zillow.com/corporate/terms-of-use/) before any access. Download links and attribution alone do not authorize automation, redistribution or model use. Obtain any required permission first. The updater checks a same-day UTC `CITYQUERY_MARKET_TERMS_REVIEWED` attestation for changed monthly files. This is an operator check, never a grant of rights. Keep source observations, computed comparisons, rankings, screenshots and recoverable text local. Exclude them from external inference, publication and exports.
* **Transportation.** CityQuery stores data obtained from the [Metropolitan Transportation Authority](https://www.mta.info/developers) locally and computes its own results. There is no implied MTA license, endorsement or warranty of accuracy or timeliness. Follow the [feed terms](https://www.mta.info/developers/terms-and-conditions), preserve original feeds, serve through your own backend and flag real-time information delayed by over a minute. Review [separate licensing for maps, symbols and branding](https://www.mta.info/doing-business-with-us/licensing-program). Follow [NYC DOT Staten Island Ferry](https://data.cityofnewyork.us/d/b57i-ri22) and [NYC Ferry developer terms](https://static.ferry.nyc/developer-tools/) separately.
* **Walking and regional maps.** [© OpenStreetMap contributors](https://www.openstreetmap.org/copyright), [ODbL 1.0](https://opendatacommons.org/licenses/odbl/1-0/), via the [BBBike New York extract](https://download.bbbike.org/osm/bbbike/NewYork/). Preserve visible credit and review database offer and share-alike obligations before external use of derived databases. The [tile policy](https://operations.osmfoundation.org/policies/tiles/) is separate.

This publication does not grant rights to third-party data, APIs, graphics or dependencies. A repository-wide software license remains a separate decision for the rights holders.
