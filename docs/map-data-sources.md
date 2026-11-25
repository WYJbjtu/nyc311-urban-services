# What CityQuery maps

**The schematic plates and shared deployment use reported 311 fields.** The separate local-review street plate uses validated point membership within the reported district cohort; see the analytical source register below. Pan and zoom show street context, not an increasingly precise incident location.

| Layer | Source and identifiers | Use |
|---|---|---|
| Borough outlines | NYC Department of City Planning, [Borough Boundaries, `gthc-hcne`](https://data.cityofnewyork.us/d/gthc-hcne), `borocode` 1–5 | Five shoreline-clipped boroughs. Names/codes correspond to Manhattan, Bronx, Brooklyn, Queens, Staten Island. |
| Community districts | NYC DCP, [Community Districts, `5crt-au7u`](https://data.cityofnewyork.us/d/5crt-au7u), `boro_cd` | Only the 59 regular districts: 101–112, 201–212, 301–318, 401–414, 501–503. Excludes 12 other/special areas in the retrieved 71-feature layer. These are **not neighborhoods**, ZIPs or NTAs. |
| Streets, parks, water, buildings and labels | Standard raster tiles from `https://tile.openstreetmap.org/{z}/{x}/{y}.png` — **© [OpenStreetMap contributors](https://www.openstreetmap.org/copyright)** | Orientation only. Leaflet 1.9.4 loads visible tiles on demand. At street zoom the rendered footprints and labels depend on the tile provider. No geocoder, browser location or address search. |

## Boundary edition and usage

The boundary-only inputs were retrieved for this build on 2026-11-24 UTC, independently of NYC 311; **no new service-request pages** were acquired. Source simplified GeoJSON is OGC CRS84 (longitude, latitude). The bundled derivative rounds coordinates to five decimals and retains only geometry, borough and regular district code. The two schematic plates use a north-up local equirectangular fit (longitude scaled by cos 40.7°), protect shared boundary vertices, simplify coastal detail at a 1.65-screen-pixel tolerance, then use a common pixel grid. All features and orientation symbols on a plate use the **same** projection. Only the district street view uses Leaflet/Web Mercator. The database does not ingest these polygons. Generalized outlines are for orientation, not surveying, legal boundaries or historical boundary reconstruction. The retrieval date is not certification that districts were unchanged throughout the request period.

`frontend/public/geography/nyc-districts.geojson`: **252,007 bytes**, SHA-256 `fd5c336ac8e4876d83f739fb82f1ea92e040d91d54d3e784f916b6ac9973e471`. This one reviewed cartographic asset is excepted from the GeoJSON Git ignore. `tests/test_atlas_evidence.py` checks its bytes, properties and 64-feature crosswalk against `backend/app/schemas/geography.py`. Distribute this version with DCP attribution and review the [NYC Open Data terms](https://opendata.cityofnewyork.us/overview/#termsofuse) before replacing it. Upstream layers can change; do not silently replace bytes and keep the same version claim.

The map permanently credits DCP and links OSM attribution. Respect the [OSMF standard tile usage policy](https://operations.osmfoundation.org/policies/tiles/): normal interactive browsing only, ordinary HTTP caching and referrer, no bulk download, prefetch, offline archive or redistribution of tiles. No provider SLA. External tile requests disclose the viewer's network address and viewed tile area to OSM, **not** individual complaint locations. For sustained public traffic arrange a suitable licensed provider/hosting; this integration is for local use. Leaflet's license is redistributed under `frontend/public/licenses/leaflet.txt`.

## Schematic landmark register

The city plate has seven orientation symbols: Central Park, Prospect Park, Flushing Meadows, Van Cortlandt Park, Snug Harbor, Brooklyn Bridge and the Statue of Liberty. The borough plate uses a smaller selection relevant to its extent. Labels try alternate placements around fixed anchors, accounting for symbols, higher-priority region names, other labels and frame bounds. Secondary labels can be omitted on narrow plates. Neither symbols nor their lettering intercept region selection. No district membership is assigned to a landmark.

The following NYC Parks names and polygons were checked against the **[NYC Parks Properties inventory (`enfh-gkve`)](https://data.cityofnewyork.us/d/enfh-gkve)** on 2026-11-24. The bounded source query requested `gispropnum,signname,borough,multipolygon` for named public properties only. For each park use the largest polygon, intersect its mid-latitude scan line (including holes), and use the midpoint of the widest interior segment. These are cartographic property labels, **not entrances**. Short forms fit the plate; `frontend/src/analysis/landmarks.ts` stores the full names and WGS84 longitude/latitude anchors.

| Borough view | Verified parks properties / identifiers |
|---|---|
| Manhattan | Central Park `M010`; Riverside Park `M071` |
| Bronx | Van Cortlandt Park `X092`; Pelham Bay Park `X039` |
| Brooklyn | Prospect Park `B073`; Marine Park `B057` |
| Queens | Flushing Meadows Corona Park `Q099`; Forest Park `Q015` |
| Staten Island | Snug Harbor Cultural Center `R116`; LaTourette Park & Golf Course `R013` |

Two non-park illustrations complete the harbor/river context. **Statue of Liberty National Monument** uses the [NPS Liberty Island reference](https://www.nps.gov/stli/planyourvisit/conditions.htm) (40.68985, −74.04528), not a surveyed statue base. **Brooklyn Bridge** uses the East River crossing (40.70607, −73.99675; [USCG First District Local Notice to Mariners](https://www.navcen.uscg.gov/sites/default/files/pdf/lnms/lnm01072026.pdf), [Library of Congress bridge record](https://www.loc.gov/item/ny1234/)). It can orient both Brooklyn and Manhattan without being assigned to any district. No landmark geometry or external lookup is requested at runtime.

## How a polygon gets its number

Borough measures use exact `administrative_area`. For district `201`, for example, both `administrative_area='BRONX'` **and** `community_board='01 BRONX'` must match. Never assign facts by the first two digits alone, a street address, map viewport, nearest centroid or PostGIS point. Missing, mismatched, special and unspecified reports remain in city/borough denominators and in the Areas table, not on a fictitious polygon. Volumes are requests, not rates per resident. Percent closed uses all matching requests; median uses only eligible closed requests. No denominator → unavailable rather than zero.

In the shared profile the street map adds one numeric label per **matched regular district** of the selected borough. A label is anchored inside the largest DCP polygon by the same interior scan-line method, independently of count, problem or time window. Pan/zoom may reveal other district totals; no finer geography is inferred. Clicking a label opens a summary for that exact district and applied cohort. Its request and analysis links use the marker's district, not the center of the viewport. No returned group → no numeric marker. There are no request-point clusters.

Borough and district selectors provide non-map navigation. Boundary failure offers retry; tile failure leaves local boundaries and aggregate reads usable. A failed read is not zero. A missing group can indicate zero **observed** volume for a verified complete period; no closure statistic is imputed. The application exposes neither point dots, raw lines of narrative, exact address/ZIP nor public radius lookup. District preview and View requests use the same server-validated pair as the polygon.

## Analytical boundaries for local neighborhood review

DCP Bytes of the Big Apple archives, **25D, published November 17, 2025** (`resEd`, `pubDate`, `idCredit` in each bundled `.shp.xml`). These are the full-resolution shoreline-clipped editions, not the later **26C** versions described by the current NYC Open Data catalogs. 25D is a single retrospective geography for the 2025 months, not a boundary history. The native `.prj` files have identical SHA-256 `496a9166511a534dc8eff570dac27cdc91c817fe605e463b7ca70b25e94fbfd9`: NAD83 / New York Long Island (ftUS), Lambert conformal conic, EPSG:2263. Output GeoJSON is lon/lat in WGS84. No simplified Socrata map export used for analysis.

| Official catalog / key | Download (retrieved 2026-11-25 UTC) | SHA-256 of analysis input |
|---|---|---|
| [2020 NTAs](https://data.cityofnewyork.us/d/9nt8-h7nd), `NTA2020` | [nynta2020_25d.zip](https://s-media.nyc.gov/agencies/dcp/assets/files/zip/data-tools/bytes/neighborhood-tabulation-areas/nynta2020_25d.zip), 04:11:56 | `3927c5607e2091526ae14d3a36777c2810a879ec6a35e29b945212a5a81df21f` |
| [2020 Census Tracts](https://data.cityofnewyork.us/d/63ge-mke6), 11-character `GEOID` | [nyct2020_25d.zip](https://s-media.nyc.gov/agencies/dcp/assets/files/zip/data-tools/bytes/census-tracts/nyct2020_25d.zip), 04:11:52 | `decee86d1b411f6b507002d2ffba1b1a707fdeaf9cf0bab126ef5f52c3874920` |
| [Community Districts](https://data.cityofnewyork.us/d/5crt-au7u), `BoroCD` | [nycd_25d.zip](https://s-media.nyc.gov/agencies/dcp/assets/files/zip/data-tools/bytes/community-districts/nycd_25d.zip), 04:11:54 | `0f93d99d447aa471c9849cdddbc7d4444a0bc72a96b1b83ae571339092fa66c5` |
| [2020 CT→NTA/CDTA equivalency](https://data.cityofnewyork.us/d/hm78-6dwm), `geoid,ntacode,cdtacode` | [ordered CSV projection](https://data.cityofnewyork.us/resource/hm78-6dwm.csv?%24limit=5000&%24select=geoid%2Cntacode%2Ccdtacode&%24order=geoid), 04:12:09. Historical table, data updated 2021-09-20, not a quarterly 25D geometry. | `d6198c6c9eda0bba8225f96688e6fce48b55ce8df600e80bb73d4d681ed8d4ce` |

The `/api/views/{dataset-id}.json` metadata for all four catalogs was inspected and retained privately at 04:10:24–27 UTC. They name NYC Department of City Planning; no separate SPDX/Creative Commons license is declared. DCP's bundled use limitations specify informational use, no warranty of accuracy, completeness or fitness, and no City/DCP liability for third-party applications. Credit DCP; retain the source metadata and [NYC Open Data terms](https://opendata.cityofnewyork.us/overview/#termsofuse). Do not infer a new redistribution license from open access. Separate OSM attribution/tile terms above still apply. See [matching and crosswalk checks](spatial-neighborhood-matching.md) and [disclosure restrictions](spatial-disclosure-policy.md).
