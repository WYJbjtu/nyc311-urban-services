"""Acquire only the authorized NYC/date subset of NCEI Daily Summaries, or rebuild offline."""

import argparse
import hashlib
import json
import math
import os
import re
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx
import shapefile
from pyproj import Transformer
from shapely import MultiPolygon, Point, Polygon, union_all
from shapely.geometry import shape

from backend.app.ai.weather_store import BASE, EDITION_KEY, END, START, VARIABLES, build

ROOT = BASE / "weather"
RAW = ROOT / "raw"
SOURCE = "https://www.ncei.noaa.gov/pub/data/ghcn/daily/"
API = "https://www.ncei.noaa.gov/access/services/data/v1"
DCP = "https://s-media.nyc.gov/agencies/dcp/assets/files/zip/data-tools/bytes/community-districts/"
DCP_HASH = "0f93d99d447aa471c9849cdddbc7d4444a0bc72a96b1b83ae571339092fa66c5"
METADATA = {n: SOURCE + n for n in ["ghcnd-stations.txt", "ghcnd-inventory.txt", "readme.txt"]}
METADATA["nycd_25d.zip"] = DCP + "nycd_25d.zip"
BOROUGHS = ("MANHATTAN", "BRONX", "BROOKLYN", "QUEENS", "STATEN ISLAND")
FT_KM = (1200 / 3937) / 1000  # EPSG:2263 US survey foot
NETWORKS = {
    "1": "CoCoRaHS",
    "C": "Cooperative",
    "W": "WBAN",
    "R": "RAWS",
    "S": "SNOTEL",
    "P": "Pre-Coop",
    "M": "WMO",
}


def url(station: str) -> str:
    if not re.fullmatch("[A-Z0-9]{11}", station):
        raise ValueError("invalid station identifier")
    return (
        f"{API}?dataset=daily-summaries&stations={station}&startDate={START}"
        f"&endDate={END}&dataTypes={','.join(VARIABLES)}&format=csv"
        "&includeAttributes=true&units=metric"
    )


def digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def save(path: Path, data: object) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, sort_keys=True, ensure_ascii=False, indent=2) + "\n")
    temp.replace(path)


def retry_transient(exc: httpx.HTTPError, attempt: int) -> None:
    """Three attempts at most. Don't retry earlier than the provider allows."""
    if attempt >= 3:
        raise exc
    delay = 2 ** (attempt - 1)
    if isinstance(exc, httpx.HTTPStatusError):
        if exc.response.status_code not in {408, 429, 500, 502, 503, 504}:
            raise exc
        retry = exc.response.headers.get("retry-after", "").strip()
        if retry:
            try:
                seconds = (
                    int(retry)
                    if retry.isdecimal()
                    else (parsedate_to_datetime(retry) - datetime.now(UTC)).total_seconds()
                )
            except (TypeError, ValueError, OverflowError):
                # A malformed server header must not disable the normal backoff.
                seconds = 0
            if seconds > 120:
                raise exc  # Leave the checkpoint intact for a later explicit resume.
            delay = max(delay, seconds)
    elif not isinstance(exc, httpx.TransportError):
        raise exc
    time.sleep(delay)


def artifact(client: httpx.Client, name: str, source: str, offline: bool) -> dict:
    path = RAW / name
    receipt = RAW / (name + ".json")
    if receipt.is_file():
        record = json.loads(receipt.read_text())
        if (
            record["file"] != name
            or record["url"] != source
            or digest(path) != record["sha256"]
            or path.stat().st_size != record["bytes"]
        ):
            raise ValueError(f"Changed source or checksum: {name}")
        return record
    if offline:
        raise FileNotFoundError(name)
    for attempt in range(3):
        try:
            response = client.get(source)
            response.raise_for_status()
            if name.endswith(".csv") and "text/csv" not in response.headers["content-type"]:
                raise ValueError(f"Not a Daily Summaries CSV: {name}")
            path.write_bytes(response.content)
            record = dict(
                file=name,
                url=source,
                sha256=digest(path),
                bytes=path.stat().st_size,
                retrieved=datetime.now(UTC).isoformat(),
                last_modified=response.headers.get("last-modified"),
                attempts=attempt + 1,
            )
            save(receipt, record)
            return record
        except httpx.HTTPError as exc:
            retry_transient(exc, attempt + 1)
    raise AssertionError


def geometry(path: Path) -> dict[str, Polygon | MultiPolygon]:
    if digest(path) != DCP_HASH:
        raise ValueError("Expected the reviewed DCP 25D boundary archive")
    areas = defaultdict(list)
    with shapefile.Reader(str(path)) as reader:
        for row in reader.iterShapeRecords():
            areas[BOROUGHS[row.record.BoroCD // 100 - 1]].append(shape(row.shape.__geo_interface__))
    polygons = {k: union_all(g) for k, g in areas.items()}
    if len(polygons) != 5 or any(not g.is_valid or g.is_empty for g in polygons.values()):
        raise ValueError("Invalid DCP boroughs")
    return polygons


def locate(point: Point, polygons: dict, buffer_km: float) -> tuple[str, str | None, float]:
    covered = [name for name, geom in polygons.items() if geom.covers(point)]
    if len(covered) > 1:
        raise ValueError("Station on shared borough boundary: review required")
    if covered:
        return "inside", covered[0], 0.0
    distance = min(point.distance(g) for g in polygons.values()) * FT_KM
    return ("buffer" if distance <= buffer_km else "outside"), None, distance


def discover(catalog: Path, inventory: Path, polygons: dict, buffer_km: float) -> dict:
    if not math.isfinite(buffer_km) or not 0 <= buffer_km <= 30:
        raise ValueError("Buffer must be between 0 and the authorized 30 km")
    project = Transformer.from_crs(4326, 2263, always_xy=True)
    left, bottom, right, top = union_all(list(polygons.values())).bounds
    pad = buffer_km / FT_KM
    stations = {}
    with catalog.open() as stream:
        for r in stream:
            lat, lon = float(r[12:20]), float(r[21:30])
            if not (39 <= lat <= 42 and -76 <= lon <= -72):
                continue  # conservative prefilter enclosing all possible NYC + 30 km bounds
            x, y = project.transform(lon, lat)
            if not (left - pad <= x <= right + pad and bottom - pad <= y <= top + pad):
                continue
            location, borough, distance = locate(Point(x, y), polygons, buffer_km)
            sid = r[:11]
            if sid in stations:
                raise ValueError(f"Duplicate station ID {sid}")
            elevation = float(r[31:37])
            stations[sid] = dict(
                id=sid,
                name=r[41:71].strip(),
                lat=lat,
                lon=lon,
                elevation_m=None if elevation == -999.9 else elevation,
                state=r[38:40].strip(),
                network=NETWORKS.get(sid[2], sid[2]),
                gsn=r[72:75].strip(),
                hcn=r[76:79].strip(),
                wmo=r[80:85].strip(),
                location=location,
                borough=borough,
                distance_km=distance,
                inventory={},
            )
    with inventory.open() as stream:
        for r in stream:
            if r[:11] not in stations:
                continue
            sid, latitude, longitude, variable, first, last = r.split()
            s = stations[sid]
            if (float(latitude), float(longitude)) != (s["lat"], s["lon"]):
                raise ValueError(f"Conflicting coordinates: {sid}")
            if variable in s["inventory"]:
                raise ValueError(f"Duplicate inventory: {sid} {variable}")
            if int(first) > int(last):
                raise ValueError(f"Invalid record interval: {sid} {variable}")
            s["inventory"][variable] = (int(first), int(last))
    for s in stations.values():
        spans = s["inventory"]
        s["record_start_year"] = min((a for a, _ in spans.values()), default=None)
        s["record_end_year"] = max((b for _, b in spans.values()), default=None)
        s["variables_2025"] = [v for v, (a, b) in spans.items() if a <= 2025 <= b]
        if s["location"] == "outside":
            status = "outside_buffer"
        elif spans and not any(a <= END.year and b >= START.year for a, b in spans.values()):
            status = "no_2025_inventory_overlap" if END.year == 2025 else "no_inventory_overlap"
        else:
            status = "eligible"  # fail open for scoped retrieval when metadata are incomplete
        s["status"] = status
        s["eligible"] = status == "eligible"
    return stations


def acquire(buffer_km: float, offline: bool) -> dict:
    RAW.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=120, headers={"Accept-Encoding": "identity"}) as client:
        metadata = [artifact(client, k, v, offline) for k, v in METADATA.items()]
        stations = discover(
            RAW / "ghcnd-stations.txt",
            RAW / "ghcnd-inventory.txt",
            geometry(RAW / "nycd_25d.zip"),
            buffer_km,
        )
        report = dict(
            dataset="NOAA NCEI GHCN-Daily / Daily Summaries",
            format_reference=(RAW / "readme.txt").read_text().splitlines()[1].strip(),
            boundary="NYC DCP 25D shoreline-clipped community districts (incl special areas)",
            distance="EPSG:2263; US survey feet × 1200/3937 metres",
            buffer_km=buffer_km,
            metadata=metadata,
            stations=stations,
        )
        eligible = [s for s in stations.values() if s["eligible"]]
        print(f"{len(stations)} candidates, {len(eligible)} inventory-eligible", flush=True)
        save(ROOT / "discovery.json", report)

        def retrieve(s: dict) -> None:
            try:
                s["source"] = artifact(client, s["id"] + ".csv", url(s["id"]), offline)
                s["status"] = "retrieved"
            except httpx.HTTPError as exc:
                s["status"] = "inaccessible"
                s["error"] = str(exc)

        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(retrieve, eligible))
        save(ROOT / "discovery.json", report)
        return report


def require_staging(root: Path = ROOT) -> None:
    if (BASE / "status.json").exists() or (not EDITION_KEY and (root / "accepted.json").exists()):
        raise ValueError("Accepted weather stores are immutable. Use refresh-data weather.")


def main() -> None:
    os.umask(0o077)
    require_staging()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--buffer-km", type=float, default=30)
    parser.add_argument("--offline", action="store_true")
    parser.add_argument("--fetch-only", action="store_true")
    opts = parser.parse_args()
    data = acquire(opts.buffer_km, opts.offline)
    if not opts.fetch_only:
        build(ROOT, data)


if __name__ == "__main__":
    main()
