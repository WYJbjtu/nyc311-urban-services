"""Map summaries from verified research editions; no service-request microdata or model tools."""

import hashlib
import io
import json
import zipfile
from collections import defaultdict
from functools import lru_cache
from statistics import fmean

import shapefile
import shapely as shp
from pyproj import Transformer
from sqlalchemy import Connection

from backend.app.ai import acs_geography, housing_store, profiles, rentals, weather
from backend.app.ai.datasets import WEATHER_COVERAGE, WEATHER_END, WEATHER_START, Study
from backend.app.ai.housing import Housing, HousingResult
from backend.app.ai.semantic import Unverified
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.map_layers import HOUSING, MARKET, MapLayer, MapQuery, MapRow, TractQuery
from backend.app.schemas.research_metrics import STATIC
from backend.app.services.research_metrics import ACS_KEYS, UNITS, snapshot

# Same accepted DCP 25D release as scripts/acs_geography.py, in EPSG:2263.
CDTA_ARCHIVE = "8711c77be3ba54a90e7623afb90d99d3699aac845f6166a06940bf0a2535a819"


class UnsupportedSelection(ValueError):
    """Valid syntax but unsupported by this source's actual coverage."""


def categories() -> list[str]:
    housing_store.edition()
    with snapshot(housing_store.STORE) as db:
        return [c for (c,) in db.execute("SELECT DISTINCT category FROM codes ORDER BY category")]


@lru_cache(maxsize=16)
def _notices(
    digest: str, start: str, end: str, level: str, severity: str | None, category: str | None
) -> HousingResult:
    cohort = Housing(
        start=start,
        end_inclusive=end,
        group_by=[level],
        classes=[severity] if severity else [],
        categories=[category] if category else [],
    )
    result = housing_store.aggregate(cohort, "H1")
    if result.edition_sha256 != digest:
        raise Unverified
    return result


def notices(q: MapQuery) -> MapLayer:
    # All three measures share one approved district or borough aggregate. Re-verify even on hits.
    digest = housing_store.edition()["sqlite_sha256"]
    start, end = str(q.start), str(q.end)
    if not housing_store.START <= start <= end <= housing_store.LAST:
        raise UnsupportedSelection
    if q.category and q.category not in categories():
        raise UnsupportedSelection
    result = _notices(digest, start, end, q.level, q.severity, q.category)
    units = {
        "violations": "violations",
        "buildings": "distinct buildings",
        "per_100_buildings": "matched violations per 100 active buildings",
    }
    notes = list(result.notes)
    if q.level == "district":
        notes.append("HPD inventory districts only. Unassigned and special areas are not mapped.")
    rows = []
    partial = end > housing_store.END
    for row in result.rows:
        m = row.metrics
        value = m[q.metric]
        # An entirely unobserved provisional group is not a confirmed zero.
        if partial and not m["violations"]:
            value = None
        denominator = {}
        if q.metric == "per_100_buildings":
            denominator = dict(
                n=m["matched_violations"] if value is not None else None, base=m["covered"]
            )
        rows.append(
            MapRow(
                code=str(row.district or row.borough),
                name=f"District {row.district % 100}" if row.district else row.label.title(),
                borough=row.borough,
                value=value,
                partial=partial,
                **denominator,
            )
        )
    return MapLayer(
        source="NYC HPD · Housing Maintenance Code Violations",
        unit=units[q.metric],
        notes=notes,
        rows=rows,
    )


def cdtas() -> dict[str, dict]:
    raw = acs_geography.STORE.read_bytes()
    if hashlib.sha256(raw).hexdigest() != acs_geography.CDTAS_SHA256:
        raise Unverified
    return {k: v for k, v in json.loads(raw).items() if v["district"] in DISTRICTS}


@lru_cache(maxsize=1)
def _outlines(archive: bytes) -> dict[str, dict]:
    """Render-only outlines. Analytics use the audited whole-tract crosswalk, never these shapes."""
    if hashlib.sha256(archive).hexdigest() != CDTA_ARCHIVE:
        raise Unverified
    inverse = Transformer.from_crs(2263, 4326, always_xy=True)
    items = {}
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        files = {
            ext: io.BytesIO(z.read(f"nycdta2020_25d/nycdta2020.{ext}"))
            for ext in ("shp", "shx", "dbf")
        }
        with shapefile.Reader(**files, encoding="cp1252") as areas:
            for rec in areas.iterShapeRecords():
                if rec.record["CDTAType"] != "0":
                    continue
                code = rec.record["CDTA2020"]
                raw = shp.geometry.shape(rec.shape.__geo_interface__)
                render = shp.transform(raw.simplify(25), inverse.transform, interleaved=False)
                render = shp.set_precision(render, 0.000001)
                if render.is_empty or render.geom_type not in {"Polygon", "MultiPolygon"}:
                    raise Unverified
                items[code] = dict(
                    code=code,
                    name=rec.record["CDTAName"],
                    borough=rec.record["BoroName"].upper(),
                    district=rec.record["BoroCode"] * 100 + int(code[2:]),
                    geometry=json.loads(shp.to_geojson(render)),
                    anchor=list(render.representative_point().coords[0]),
                )
    return items


def boundaries(borough: str) -> list[dict]:
    areas = cdtas()
    archive = acs_geography.STORE.parent / "raw/nycdta2020_25d.zip"
    items = _outlines(archive.read_bytes())
    if items.keys() != areas.keys() or any(
        item["district"] != areas[code]["district"] or item["name"] != areas[code]["name"]
        for code, item in items.items()
    ):
        raise Unverified
    return [item for item in items.values() if item["borough"] == borough]


def survey(q: MapQuery) -> MapLayer:
    path, signature = profiles.snapshot(q.vintage)
    key = ACS_KEYS[q.metric]
    definition = profiles.MEASURES[key].definition()
    notes = [
        f"{definition.source} · {definition.universe}. "
        "Survey estimates with 90% margins of error where available."
    ]
    if q.level == "cdta":
        regions = [
            (code, a["name"], DISTRICTS[a["district"]][0], a["tracts"])
            for code, a in cdtas().items()
        ]
        notes.append(
            "DCP 25D CDTA sums of whole tracts, not community districts. Special areas omitted; "
            "combined margins use the root sum of squares."
        )
    else:
        regions = [(b, b.title(), b, [profiles.GEOIDS[b]]) for b in BOROUGHS]
        if key == "population":
            notes.append(
                "Controlled county estimates have no numeric margin of error; not exact headcounts."
            )
        if key == "rent":
            notes.append(
                "Gross rent with applicable utilities in survey-end dollars, not asking rent."
            )
    rows = []
    with snapshot(path) as db:
        for code, name, borough, ids in regions:
            cells = profiles.read_cells(db, ids, [key])
            rows.append(
                MapRow(
                    code=code,
                    name=name,
                    borough=borough,
                    value=cells[key],
                    moe=cells[key + "_moe"],
                    partial=False,
                )
            )
    if (path, signature) != profiles.snapshot(q.vintage):
        raise Unverified
    return MapLayer(
        source=f"U.S. Census Bureau · ACS {profiles.SURVEY[q.vintage]}",
        unit=UNITS[q.metric],
        notes=notes,
        rows=rows,
    )


def survey_tracts(c: Connection, q: TractQuery) -> dict:
    """Public Census cells keyed to reviewed tracts. No request/assignment table access."""
    area = cdtas().get(q.cdta)
    if not area:
        raise UnsupportedSelection
    # DCP 25D has no shoreline polygon for this BK13 tract (acs-geography.md).
    # Keep its ACS cell in the whole-CDTA sum; never assign it another outline.
    unmapped = ["36047990100"] if q.cdta == "BK13" else []
    ids = set(area["tracts"]) - set(unmapped)
    outlines = (
        c.exec_driver_sql(
            "SELECT code,anchor,outline FROM cq_spatial.area WHERE kind='tract' "
            "AND parent_cdta=%(code)s ORDER BY code LIMIT 257",
            {"code": q.cdta},
        )
        .mappings()
        .all()
    )
    if not 0 < len(ids) <= 256 or len(outlines) != len(ids) or {r["code"] for r in outlines} != ids:
        raise Unverified
    path, signature = profiles.snapshot("acs5_2024")
    key = ACS_KEYS[q.metric]
    items = []
    with snapshot(path) as db:
        for feature in outlines:
            code = feature["code"]
            cells = profiles.read_cells(db, [code], [key])
            items.append(
                dict(
                    code=code,
                    anchor=feature["anchor"],
                    geometry=json.loads(feature["outline"]),
                    value=cells[key],
                    moe=cells[key + "_moe"],
                )
            )
    if (path, signature) != profiles.snapshot("acs5_2024"):
        raise Unverified
    return dict(cdta=q.cdta, metric=q.metric, items=items, unmapped=unmapped)


def market(q: MapQuery) -> MapLayer:
    _, records = rentals.edition("market")
    local = q.level == "provider"
    scope = ("zip" if q.metric == "zori" else "neighborhood") if local else "borough"
    provider = "Zillow Research" if q.metric == "zori" else "StreetEasy"
    series = [r for r in records if r["metric"] == q.metric and r["bedrooms"] == q.bedrooms]
    if not any(q.month in r["values"] for r in series):
        raise UnsupportedSelection
    rows = []
    for r in series:
        if r["level"] != scope or (local and q.borough != r["borough"]):
            continue
        value = r["values"].get(q.month)
        rows.append(
            MapRow(
                code=r["region_id"] if local else r["borough"],
                name=r["label"] if local else r["borough"].title(),
                borough=r["borough"],
                value=value,
                partial=value is None,
            )
        )
    notes = [
        rentals.DEFINITIONS[q.metric],
        "Direct provider series. Missing months are not zero. Local display only; no export.",
    ]
    if local:
        notes.append("Provider areas are not community districts or census tracts.")
        if not rows:
            notes.append(
                "No local provider series for this borough. Use the borough series as context only."
            )
    elif {r.code for r in rows} != set(BOROUGHS):
        raise Unverified
    return MapLayer(
        source=f"{provider} · {rentals.ATTRIBUTION}",
        unit=UNITS[q.metric],
        notes=notes,
        rows=sorted(rows, key=lambda r: r.name),
    )


def stations(q: MapQuery) -> MapLayer:
    start, end = str(q.start), str(q.end)
    if not WEATHER_START <= start <= end <= WEATHER_END:
        raise UnsupportedSelection
    variable = "PRCP" if q.metric == "rain" else "TAVG"
    study = Study(operation="summary", variable=variable, start=start, end_inclusive=end)
    weather.edition()
    sites, observations = weather.load(study)
    values = defaultdict(list)
    for (sid, _), (value, _) in observations.items():
        values[sid].append(value)
    n_days = len(study.days)
    cutoff = WEATHER_COVERAGE.get("scaled_through", WEATHER_END)
    rows = []
    for site in sites:
        if not (numbers := values.get(site.id)):
            continue
        rows.append(
            MapRow(
                code=site.id,
                name=site.name,
                borough=site.borough,
                lat=site.lat,
                lon=site.lon,
                n=len(numbers),
                value=sum(numbers) if variable == "PRCP" else fmean(numbers),
                partial=len(numbers) != n_days or end > cutoff,
            )
        )
    return MapLayer(
        source="NOAA GHCN-Daily"
        if variable == "PRCP"
        else "NOAA GHCN-Daily · NOAA CO-OPS · IEM NY_ASOS",
        unit=UNITS[q.metric],
        rows=rows,
        notes=[
            "Reporting stations in NYC and a 30 km buffer. Not district averages.",
            "Precipitation sums over observed days only; traces count as zero."
            if variable == "PRCP"
            else "Daily means include midpoints of extremes and qualifying hourly averages.",
            f"Partial: fewer than {n_days} days or dates after {cutoff}. Compare like coverage.",
        ],
    )


def project(q: MapQuery) -> MapLayer:
    if q.metric in HOUSING:
        layer = notices(q)
    elif q.metric in STATIC:
        layer = survey(q)
    elif q.metric in MARKET:
        layer = market(q)
    else:
        layer = stations(q)
    if len({r.code for r in layer.rows}) != len(layer.rows):
        raise Unverified
    return layer
