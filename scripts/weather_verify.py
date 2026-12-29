"""Independently audit the weather snapshot. Offline unless --fetch-unit-audit is given."""

import argparse
import csv
import hashlib
import json
import os
import re
import sqlite3
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import shapefile
from pyproj import Transformer
from shapely import Point, STRtree, transform
from shapely.geometry import shape

from backend.app.ai.weather_store import BASE, END, START

ROOT = BASE / "weather"
RAW = ROOT / "raw"
BOROUGHS = {1: "MANHATTAN", 2: "BRONX", 3: "BROOKLYN", 4: "QUEENS", 5: "STATEN ISLAND"}
VARIABLES = ["PRCP", "SNOW", "SNWD", "TAVG", "TMAX", "TMIN"]


def check(valid: bool, problem: str) -> None:
    if not valid:
        raise ValueError(problem)


def verify_geography(data: dict) -> Counter:
    # Separate UTM pass over the unmerged 71 polygons and the full inventory, not
    # discovery's padded rectangle, borough unions, or US survey foot conversion.
    project = Transformer.from_crs(2263, 32618, always_xy=True)
    locate = Transformer.from_crs(4326, 32618, always_xy=True)
    areas = []
    owners = []
    with shapefile.Reader(str(RAW / "nycd_25d.zip")) as reader:
        for record in reader.iterShapeRecords():
            geom = shape(record.shape.__geo_interface__)
            areas.append(transform(geom, project.transform, interleaved=False))
            owners.append(BOROUGHS[record.record.BoroCD // 100])
    index = STRtree(areas)
    coords = {}
    active = set()
    for record in (RAW / "ghcnd-inventory.txt").read_text().splitlines():
        sid, y, x, _, begin, end = record.split()
        lat, lon = float(y), float(x)
        if 38 < lat < 43 and -77 < lon < -71:
            coords[sid] = (lon, lat)
            if int(begin) <= END.year and int(end) >= START.year:
                active.add(sid)
    included = {}
    for sid, (lon, lat) in coords.items():
        point = Point(*locate.transform(lon, lat))
        nearest = index.nearest(point)
        distance = point.distance(areas[nearest]) / 1000
        if distance <= data["buffer_km"]:
            included[sid] = owners[nearest] if distance == 0 else None
    candidates = data["stations"]
    check(
        included
        == {sid: s["borough"] for sid, s in candidates.items() if s["location"] != "outside"},
        "Independent geographic inclusion mismatch",
    )
    expected = active & included.keys()
    check(expected == {sid for sid, s in candidates.items() if s["eligible"]}, "Inventory mismatch")
    check(
        expected == {sid for sid, s in candidates.items() if "source" in s}, "Incomplete retrieval"
    )
    return Counter(included[sid] or "REFERENCE" for sid in sorted(expected))


def decode(line: str) -> list[str]:
    # This endpoint emits either empty fields or quoted fields, with embedded commas
    # only in attributes. Fail if a new dialect appears; no use of ingestion's DictReader.
    tokens = re.findall(r'(?:^|,)(?:"([^"]*)"|(?=,|$))', line)
    check(len(tokens) == 14, "Unexpected quoted field count")
    return tokens


def raw_cells(path: Path) -> tuple[dict, dict]:
    lines = path.read_text().splitlines()
    if not lines:
        return {}, {}
    header = decode(lines[0])
    columns = {v: (header.index(v), header.index(v + "_ATTRIBUTES")) for v in VARIABLES}
    cells = {}
    excluded = {}
    dates = set()
    for line in lines[1:]:
        row = decode(line)
        sid, day = row[:2]
        check(sid == path.stem and day not in dates, "Station or duplicate date mismatch")
        dates.add(day)
        check(
            START <= date.fromisoformat(day) <= END,
            "Date scope",
        )
        usable = {}
        for v, (n, a) in columns.items():
            raw, flags = row[n], row[a]
            if not raw and not flags:
                continue
            number = Decimal(raw) if raw else None
            m, q, source, *_ = flags.split(",")
            if (
                q
                or not source
                or m in ("I", "P", "L")
                or (v == "PRCP" and m == "H")
                or number is None
                or not number.is_finite()
                or (v[0] == "T" and not -50 <= number <= 55)
                or (v[0] != "T" and not 0 <= number <= (1000 if v == "PRCP" else 5000))
                or (m == "T" and (number != 0 or v[0] == "T"))
            ):
                excluded[(sid, day, v)] = (raw, flags)
                continue
            usable[v] = (number, "trace" if m == "T" else "observed", flags)
        if "TMAX" in usable and "TMIN" in usable:
            hi, lo = usable["TMAX"][0], usable["TMIN"][0]
            if hi < lo:
                for v in ("TMAX", "TMIN"):
                    excluded[(sid, day, v)] = (row[columns[v][0]], usable.pop(v)[2])
            else:
                if "TAVG" in usable and not lo <= usable["TAVG"][0] <= hi:
                    excluded[(sid, day, "TAVG")] = (row[columns["TAVG"][0]], usable.pop("TAVG")[2])
                usable.setdefault("TAVG", ((lo + hi) / Decimal(2), "derived", ""))
        for v, (number, kind, flags) in usable.items():
            cells[(sid, day, v)] = (number, kind, flags, "degC" if v.startswith("T") else "mm")
    return cells, excluded


def verify_cells(data: dict, db: sqlite3.Connection) -> dict:
    expected = {}
    rejected = {}
    for station in data["stations"].values():
        if "source" in station:
            good, bad = raw_cells(RAW / station["source"]["file"])
            expected.update(good)
            rejected.update(bad)
    for sid, day, v, raw, attr in db.execute(
        "SELECT station,date,variable,raw,attributes FROM rejected"
    ):
        check(rejected.pop((sid, day, v)) == (raw, attr), "Mismatch on a quality exclusion")
    check(not rejected, "Unaccounted rejected raw observations")
    groups = defaultdict(list)
    provider_counts = Counter((sid, v) for sid, _, v in expected)
    for sid, s in data["stations"].items():
        if s["status"] == "accepted":
            groups[(s["name"], s["lat"], s["lon"])].append(sid)
    counts = {}
    for ids in groups.values():
        site = max(ids)  # WBAN sorts after COOP for the reviewed co-location
        for v in VARIABLES:
            best = max((provider_counts[sid, v], sid) for sid in ids)
            check(data["sites"][site]["variables"][v]["usable"] == best[0], "Coverage mismatch")
            if best[0]:
                counts[site, v] = best[1]
    totals = Counter()
    for table in ("observations", "alternate_series"):
        for site, day, v, val, kind, attr, sid, unit in db.execute(f"SELECT * FROM {table}"):
            check((counts[site, v] == sid) == (table == "observations"), "Incorrect site weighting")
            check(
                expected.pop((sid, day, v)) == (Decimal(str(val)), kind, attr, unit),
                f"Value mismatch: {sid} {v} {day}",
            )
            totals[table] += 1
    check(not expected, "Lost source observations")
    check(len(groups) == db.execute("SELECT count(*) FROM stations").fetchone()[0], "Lost stations")
    return dict(totals)


def check_units(data: dict, fetch: bool) -> dict:
    """Convert an independent US-unit export. It is validation evidence, never an input series."""
    from scripts.weather import artifact, url

    audits = []
    pairs = Counter()
    errors = Counter()
    # Both are reviewed within the requested region; one has snowfall and one observed TAVG.
    with httpx.Client(timeout=60, headers={"Accept-Encoding": "identity"}) as client:
        for sid in ("USW00014732", "USW00094741"):
            if sid not in data["sites"]:
                continue
            name = f"unit-audit-{sid}.csv"
            if not fetch and not (RAW / name).exists():
                continue
            source = url(sid).replace("units=metric", "units=standard")
            audits.append(artifact(client, name, source, not fetch))
            with (RAW / name).open() as us, (RAW / (sid + ".csv")).open() as metric:
                for a, b in zip(csv.DictReader(us), csv.DictReader(metric), strict=True):
                    check(
                        a["STATION"] == b["STATION"] == sid and a["DATE"] == b["DATE"], "Audit keys"
                    )
                    for v in VARIABLES:
                        check(
                            a[v + "_ATTRIBUTES"] == b[v + "_ATTRIBUTES"]
                            and bool(a[v]) == bool(b[v]),
                            "Audit attributes",
                        )
                        if not a[v]:
                            continue
                        n = float(a[v])
                        converted = (n - 32) * 5 / 9 if v.startswith("T") else n * 25.4
                        tolerance = 0.28 if v.startswith("T") else (0.128 if v == "PRCP" else 1.271)
                        error = abs(converted - float(b[v]))
                        check(error <= tolerance, f"Unit mismatch {sid} {v}")
                        pairs[v] += 1
                        errors[v] = max(errors[v], round(error, 6))
    return dict(receipts=audits, pairs=pairs, max_error=errors)


def verify(fetch_unit_audit: bool = False) -> dict:
    data = json.loads((ROOT / "accepted.json").read_text())
    store = ROOT / "accepted.sqlite"
    check(hashlib.sha256(store.read_bytes()).hexdigest() == data["sqlite_sha256"], "Store checksum")
    receipts = [s["source"] for s in data["stations"].values() if "source" in s]
    for receipt in [*data["metadata"], *receipts]:
        content = (RAW / receipt["file"]).read_bytes()
        check(
            hashlib.sha256(content).hexdigest() == receipt["sha256"]
            and len(content) == receipt["bytes"],
            "Source checksum: " + receipt["file"],
        )
    eligible = verify_geography(data)
    with closing(sqlite3.connect(f"file:{store}?mode=ro", uri=True)) as db:
        checked = verify_cells(data, db)
        summary = {}
        for v in VARIABLES:
            kinds = dict(
                db.execute(
                    "SELECT kind,count(*) FROM observations WHERE variable=? GROUP BY kind", (v,)
                )
            )
            n_sites = db.execute(
                "SELECT count(DISTINCT station) FROM observations WHERE variable=?", (v,)
            ).fetchone()[0]
            summary[v] = dict(stations=n_sites, usable=sum(kinds.values()), **kinds)
        quality = dict(db.execute("SELECT reason,count(*) FROM rejected GROUP BY reason"))
        population = dict(
            db.execute(
                "SELECT coalesce(borough,'REFERENCE'),count(*) FROM stations GROUP BY borough"
            )
        )
        with (ROOT / "sites.csv").open("w", newline="") as stream:
            writer = csv.writer(stream, lineterminator="\n")
            writer.writerow(
                [
                    "site",
                    "source_ids",
                    "name",
                    "borough",
                    "km_outside",
                    "days",
                    *VARIABLES,
                    "derived_TAVG",
                ]
            )
            for sid, name, borough, km in db.execute(
                "SELECT id,name,borough,distance_km FROM stations "
                "ORDER BY borough IS NULL,borough,name"
            ):
                s = data["sites"][sid]
                writer.writerow(
                    [
                        sid,
                        "+".join(s["source_ids"]),
                        name,
                        borough or "REFERENCE",
                        round(km, 3),
                        s["days"],
                        *(s["variables"][v]["usable"] for v in VARIABLES),
                        s["variables"]["TAVG"]["derived"],
                    ]
                )
    return dict(
        eligible=eligible,
        unit_audit=check_units(data, fetch_unit_audit),
        sites=population,
        summary=summary,
        quality=quality,
        **checked,
        statuses=Counter(s["status"] for s in data["stations"].values()),
        observation_bytes=sum(r["bytes"] for r in receipts),
        metadata_bytes=sum(r["bytes"] for r in data["metadata"]),
        database_bytes=store.stat().st_size,
        sqlite_sha256=data["sqlite_sha256"],
    )


if __name__ == "__main__":
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fetch-unit-audit", action="store_true")
    report = (
        json.dumps(verify(parser.parse_args().fetch_unit_audit), sort_keys=True, indent=2) + "\n"
    )
    (ROOT / "verified.json").write_text(report)
    print(report)
