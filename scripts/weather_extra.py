"""Acquire the reviewed NYC county byte ranges and independent hourly instruments only."""

import argparse
import calendar
import csv
import json
import math
import sqlite3
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from statistics import fmean
from zoneinfo import ZoneInfo

import httpx
from pyproj import Geod, Transformer
from shapely import Point

from backend.app.ai.weather_store import DAYS, EDITION_KEY, END, SCHEMA, START, UNITS
from scripts.weather import (
    DCP_HASH,
    digest,
    geometry,
    locate,
    require_staging,
    retry_transient,
    save,
)
from scripts.weather import RAW as BASE_RAW
from scripts.weather import ROOT as BASE

ROOT = BASE.parent / "weather-extra"
RAW = ROOT / "raw"
NY = ZoneInfo("America/New_York")
GRID = "https://www.ncei.noaa.gov/data/nclimgrid-daily/"
NOS = "https://api.tidesandcurrents.noaa.gov/"
IEM = "https://mesonet.agron.iastate.edu/"
# NCEI state 30 = FIPS 36. Same byte offsets across the twenty fixed-day scaled CSVs.
# Validate the response range AND the complete county/month/variable header before use.
COUNTIES = {
    "005": ("Bronx", "BRONX", 632060, 632409),
    "047": ("Kings", "BROOKLYN", 639458, 639807),
    "061": ("New York", "MANHATTAN", 641922, 642274),
    "081": ("Queens", "QUEENS", 645439, 645789),
    "085": ("Richmond", "STATEN ISLAND", 646145, 646497),
}
COOPS = {"8518750": "The Battery", "8516945": "Kings Point", "8530973": "Robbins Reef"}
JRB = "USI0000KJRB"
EXTRA_SCHEMA = """
CREATE TABLE area_daily(borough TEXT, fips TEXT, date TEXT, variable TEXT, value REAL NOT NULL,
    unit TEXT, source TEXT, PRIMARY KEY(borough, date, variable)) WITHOUT ROWID;
CREATE TABLE hourly_quality(station TEXT REFERENCES stations(id), date TEXT,
    expected INTEGER, reported INTEGER, valid INTEGER, used INTEGER,
    PRIMARY KEY(station,date)) WITHOUT ROWID;
"""


def months() -> list[date]:
    return [
        date(year, m, 1)
        for year in range(START.year, END.year + 1)
        for m in range(1, 13)
        if START <= date(year, m, 1) <= END
    ]


def month_key(month: date) -> str:
    return month.strftime("%Y%m" if EDITION_KEY else "%m")


def sources() -> dict[str, tuple[str, str | None]]:
    stop = datetime.combine(END + timedelta(days=1), datetime.min.time(), NY).astimezone(UTC)
    files = {
        "method.pdf": (GRID + "doc/nclimgrid-daily_v1-0-0_user-guide.pdf", None),
        "codes.csv": (GRID + "doc/us-state-codes_ncei-to-fips.csv", None),
        "iem.html": (IEM + "disclaimer.php", None),
        "nos.html": ("https://tidesandcurrents.noaa.gov/disclaimers.html", None),
        "flags.html": (NOS + "api/prod/responseHelp.html", None),
        "ny_asos.json": (IEM + "geojson/network/NY_ASOS.geojson", None),
        "JRB.csv": (
            IEM + "cgi-bin/request/asos.py?station=JRB&network=NY_ASOS&sts=2025-01-01T05:00Z"
            f"&ets={stop:%Y-%m-%dT%H:%MZ}&tz=UTC&format=onlycomma&data=tmpf&data=p01i&report_type=3",
            None,
        ),
    }
    for code in COOPS:
        files[code + ".json"] = (
            NOS + f"mdapi/prod/webapi/stations/{code}.json?expand=sensors",
            None,
        )
    for month in months():
        for var in ("tavg", "prcp"):
            prefix = f"{var}-{month:%Y%m}-cty-"
            edition = "scaled"
            if EDITION_KEY:
                index = (ROOT.parent / f"grid-{month.year}.html").read_text()
                if prefix + "scaled.csv" not in index:
                    if prefix + "prelim.csv" not in index:
                        if month.year == END.year and month.month == END.month:
                            continue
                        raise ValueError(f"Missing historical grid: {prefix}")
                    edition = "prelim"
            filename = f"{prefix}{edition}.csv"
            for fips, (_, _, first, last) in COUNTIES.items():
                files[fips + "-" + filename] = (
                    GRID + f"access/averages/{month.year}/" + filename,
                    f"{first}-{last}",
                )
        start = datetime.combine(month, datetime.min.time(), NY)
        next_month = start + timedelta(days=calendar.monthrange(month.year, month.month)[1])
        end = min(next_month.astimezone(UTC), stop) - timedelta(hours=1)
        start = start.astimezone(UTC)
        for code in COOPS:
            files[f"{code}-{month_key(month)}.json"] = (
                NOS + f"api/prod/datagetter?begin_date={start:%Y%m%d}%20{start:%H}:00"
                f"&end_date={end:%Y%m%d}%20{end:%H}:00&station={code}&product=air_temperature"
                "&units=metric&time_zone=gmt&format=json&interval=h&application=CityQueryResearch",
                None,
            )
    return files


def acquire(offline: bool) -> dict:
    files = sources()
    RAW.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=35, headers={"Accept-Encoding": "identity"}) as client:

        def get(name: str) -> dict:
            url, span = files[name]
            path = RAW / name
            receipt = RAW / (name + ".receipt.json")
            if receipt.exists():
                r = json.loads(receipt.read_text())
                if (r["url"], r["range"], r["bytes"], r["sha256"]) != (
                    url,
                    span,
                    path.stat().st_size,
                    digest(path),
                ):
                    raise ValueError(f"Changed cached input: {name}")
                return r
            if offline:
                raise FileNotFoundError(name)
            headers = {"Range": "bytes=" + span} if span else {}
            for attempt in range(1, 4):
                try:
                    with client.stream("GET", url, headers=headers) as response:
                        response.raise_for_status()
                        if span and (
                            response.status_code != 206
                            or response.headers.get("content-range") != f"bytes {span}/1093490"
                        ):
                            raise ValueError(f"Expected NYC byte range: {name}")
                        content = response.read()
                        if not content or (
                            name.endswith(".json") and "error" in json.loads(content)
                        ):
                            raise ValueError(f"Unexpected source: {name}")
                    path.write_bytes(content)
                    record = dict(
                        url=url,
                        range=span,
                        bytes=len(content),
                        sha256=digest(path),
                        retrieved=datetime.now(UTC).isoformat(),
                        attempts=attempt,
                        last_modified=response.headers.get("last-modified"),
                    )
                    save(receipt, record)
                    return record
                except httpx.HTTPError as exc:
                    retry_transient(exc, attempt)
            raise AssertionError

        with ThreadPoolExecutor(3) as pool:
            return dict(zip(files, pool.map(get, files), strict=True))


def grid_row(
    line: str, fips: str, m: int, var: str, year: int = 2025, *, preliminary: bool = False
) -> list[tuple[str, float]]:
    county = COUNTIES[fips][0]
    (fields,) = csv.reader(line.splitlines(), strict=True)
    if len(fields) != 37 or fields[:6] != [
        "cty",
        "30" + fips,
        "NY: " + county + " County",
        str(year),
        f"{m:02}",
        var,
    ]:
        raise ValueError("Unexpected geographic or temporal identity")
    days = calendar.monthrange(year, m)[1]
    result = []
    for d, cell in enumerate(fields[6:], 1):
        value = float(cell)
        if d > days:
            if value != -999.99:
                raise ValueError("Unexpected value on impossible date")
        elif preliminary and value == -999.99:
            continue
        elif not (-50 <= value <= 55 if var == "TAVG" else 0 <= value <= 1000):
            raise ValueError("Invalid or missing grid value")
        else:
            result.append((date(year, m, d).isoformat(), value))
    return result


def stations() -> dict:
    with (RAW / "ny_asos.json").open() as stream:
        (jrb,) = (f for f in json.load(stream)["features"] if f["id"] == "JRB")
    p = jrb["properties"]
    if p["attributes"]["GHCNH_ID"] != JRB or p["network"] != "NY_ASOS":
        raise ValueError("Expected IEM JRB")
    lon, lat = jrb["geometry"]["coordinates"]
    sites = {JRB: (p["sname"], lat, lon, "IEM NY_ASOS", "JRB")}
    for code, name in COOPS.items():
        (s,) = json.loads((RAW / (code + ".json")).read_bytes())["stations"]
        if (
            s["id"] != code
            or s["name"] != name
            or not any(k["name"] == "Air Temperature" for k in s["sensors"]["sensors"])
        ):
            raise ValueError("Changed NOS station")
        sites["NOSC" + code] = (name, s["lat"], s["lng"], "NOAA NOS CO-OPS", code)
    return sites


def hourly(code: str, lat: float, lon: float) -> dict[datetime, float | None]:
    records = {}
    for month in months() if code != "JRB" else [None]:
        if month:
            source = json.loads((RAW / f"{code}-{month_key(month)}.json").read_bytes())
            s = source["metadata"]
            if (
                s["id"] != code
                or abs(float(s["lat"]) - lat) > 0.0001
                or abs(float(s["lon"]) - lon) > 0.0001
            ):
                raise ValueError("Station mismatch")
            rows = source["data"]
        else:
            # Hourly precipitation has a suspicious dry run Jan–Jun. Never infer rain from it.
            rows = list(csv.DictReader((RAW / "JRB.csv").read_text().splitlines(), strict=True))
        for r in rows:
            if month:
                stamp = r["t"]
                value = float(r["v"]) if r["v"] and r["f"] == "0,0,0" else None
            else:
                if r["station"] != code:
                    raise ValueError("Unexpected ASOS identifier")
                stamp = r["valid"]
                value = None if r["tmpf"] == "M" else (float(r["tmpf"]) - 32) / 1.8
            hour = datetime.strptime(stamp, "%Y-%m-%d %H:%M").replace(tzinfo=UTC)
            if month and hour.minute:
                raise ValueError("Expected top of hour")
            hour = hour.replace(minute=0)
            local = hour.astimezone(NY)
            if (
                not START <= local.date() <= END
                or (month and local.date().replace(day=1) != month)
                or hour in records
            ):
                raise ValueError("Out-of-scope or duplicate hour")
            records[hour] = value if value is not None and -50 <= value <= 55 else None
    return records


def summarize(records: dict[datetime, float | None]) -> list[tuple]:
    """One slot per UTC hour (including 23-slot DST days). No missing-hour imputation."""
    groups = defaultdict(dict)
    for stamp, value in records.items():
        local = stamp.astimezone(NY)
        groups[local.date()][stamp] = value
    days = []
    for i in range(DAYS):
        day = START + timedelta(days=i)
        midnight = datetime.combine(day, datetime.min.time(), NY)
        expected = round(((midnight + timedelta(days=1)).timestamp() - midnight.timestamp()) / 3600)
        valid = [v for v in groups[day].values() if v is not None]
        # Require >=90% of slots and representation throughout the diurnal cycle.
        sectors = {t.astimezone(NY).hour // 6 for t, v in groups[day].items() if v is not None}
        usable = len(valid) >= math.ceil(0.90 * expected) and len(sectors) == 4
        days.append(
            (
                day.isoformat(),
                expected,
                len(groups[day]),
                len(valid),
                round(fmean(valid), 6) if usable else None,
            )
        )
    return days


def build(inputs: dict) -> dict:
    if "NewYork,NY,30,36" not in (RAW / "codes.csv").read_text().splitlines():
        raise ValueError("Unexpected NCEI state code")
    old = BASE / "accepted.sqlite"
    baseline = digest(old)
    if baseline != json.loads(old.with_suffix(".json").read_text())["sqlite_sha256"]:
        raise ValueError("Changed baseline")
    with closing(sqlite3.connect(old.as_uri() + "?mode=ro", uri=True)) as db:
        locations = {
            sid: (lon, lat) for sid, lon, lat in db.execute("SELECT id,lon,lat FROM stations")
        }
    polygons = geometry(BASE_RAW / "nycd_25d.zip")
    project = Transformer.from_crs(4326, 2263, always_xy=True)
    geod = Geod(ellps="WGS84")
    temp = ROOT / "candidate.sqlite"
    temp.unlink(missing_ok=True)
    summary = {}
    with closing(sqlite3.connect(temp)) as db, db:
        db.executescript("PRAGMA foreign_keys=ON;" + SCHEMA + EXTRA_SCHEMA)
        for filename in inputs:
            if "-cty-" not in filename:
                continue
            fips, label, period, _, product = filename.split("-")
            area, var = COUNTIES[fips][1], label.upper()
            vals = grid_row(
                (RAW / filename).read_text(),
                fips,
                int(period[4:]),
                var,
                int(period[:4]),
                preliminary=product == "prelim.csv",
            )
            if not vals or any(not START <= date.fromisoformat(d) <= END for d, _ in vals):
                raise ValueError("Invalid grid dates")
            db.executemany(
                "INSERT INTO area_daily VALUES(?,?,?,?,?,?,?)",
                [(area, "36" + fips, d, var, v, UNITS[var], filename) for d, v in vals],
            )
        for sid, (name, lat, lon, network, code) in stations().items():
            location, area, km = locate(Point(*project.transform(lon, lat)), polygons, 30)
            nearest = min(geod.inv(lon, lat, *xy)[2] for xy in locations.values())
            if sid in locations or location == "outside" or nearest < 100:
                raise ValueError(
                    "Duplicate, near-coincident or out-of-region station; review required"
                )
            locations[sid] = (lon, lat)
            db.execute(
                "INSERT INTO stations VALUES(?,?,?,?,?,?,?,?)",
                (sid, name, lat, lon, area, km, None, network),
            )
            daily = summarize(hourly(code, lat, lon))
            values = []
            for day, expected, reported, valid, mean in daily:
                db.execute(
                    "INSERT INTO hourly_quality VALUES(?,?,?,?,?,?)",
                    (sid, day, expected, reported, valid, mean is not None),
                )
                if mean is not None:
                    values.append(
                        (
                            sid,
                            day,
                            "TAVG",
                            mean,
                            "observed",
                            f"hourly {valid}/{expected}",
                            code,
                            "degC",
                        )
                    )
            if not values:
                raise ValueError(f"No accepted daily means for {code}")
            db.executemany("INSERT INTO observations VALUES(?,?,?,?,?,?,?,?)", values)
            summary[sid] = dict(
                name=name,
                lat=lat,
                lon=lon,
                network=network,
                station=code,
                borough=area,
                distance_to_boundary_km=km,
                nearest_other_m=nearest,
                valid_hours=sum(row[3] for row in daily),
                TAVG_days=len(values),
            )
        grid_count = db.execute("SELECT count(*) FROM area_daily").fetchone()[0]
        if grid_count < (END.replace(day=1) - START).days * 10 or db.execute(
            "PRAGMA integrity_check"
        ).fetchone() != ("ok",):
            raise ValueError("Failed completeness or integrity check")
    receipt = dict(
        sources=inputs,
        bytes=sum(r["bytes"] for r in inputs.values()),
        start=START.isoformat(),
        end=END.isoformat(),
        units=UNITS,
        stations=summary,
        grid="NOAA nClimGrid-Daily; NCEI county TAVG and PRCP; scaled/prelim per file",
        grid_values=grid_count,
        day="America/New_York hourly samples; >=90%, four 6h blocks. Grid: NOAA nominal dates.",
        dcp_25d_sha256=DCP_HASH,
        baseline_sha256=baseline,
        sqlite_sha256=digest(temp),
    )
    temp.replace(ROOT / "accepted.sqlite")
    save(ROOT / "accepted.json", receipt)
    return receipt


def main() -> None:
    require_staging(ROOT)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--acquire", action="store_true", help="Fetch uncached approved inputs only"
    )
    result = build(acquire(not parser.parse_args().acquire))
    print(json.dumps({k: v for k, v in result.items() if k != "sources"}, indent=2))


if __name__ == "__main__":
    main()
