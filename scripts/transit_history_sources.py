"""Socrata transport statistics. Partitioned projections, not downloader-side sampling."""

import gzip
import hashlib
import json
import shutil
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import UTC, date, datetime, timedelta
from pathlib import Path

import httpx

from backend.app.local_paths import DATA

ROOT = DATA / "ai/transit-history"
DOMAIN = "https://data.ny.gov"
SUBWAY = "5wq4-mkjj"
BUS = "gxb3-akrn"
DAILY = "sayj-mze2"
MONTHLY = "xfre-bxip"
HOURLY = (SUBWAY, BUS)
SMALL = (
    DAILY,
    MONTHLY,
    "r7qk-6tcy",
    "8mkn-d32t",
    "g937-7k7c",
    "ereg-mcvp",
    "f6rf-2a3t",
    "6kq9-5ikh",
    "83hw-i6xw",
    "fccm-griq",
)
SOURCES = SMALL + HOURLY
FIRST = date(2025, 1, 1)
# The grain and metric names are part of the acquisition contract. Reject silent schema drift.
COLUMNS = {
    DAILY: "date mode count",
    MONTHLY: "month agency ridership",
    SUBWAY: "transit_timestamp transit_mode station_complex_id station_complex borough "
    "payment_method fare_class_category ridership transfers latitude longitude georeference",
    BUS: "transit_timestamp bus_route payment_method fare_class_category ridership transfers",
    "r7qk-6tcy": "month division line period num_passengers additional_platform_time "
    "additional_train_time total_apt total_att over_five_mins over_five_mins_perc "
    "customer_journey_time",
    "8mkn-d32t": "month borough trip_type route_id period number_of_customers "
    "additional_bus_stop_time additional_travel_time customer_journey_time",
    "g937-7k7c": "month division line day_type reporting_category incidents",
    "ereg-mcvp": "month division line day_type category count",
    "f6rf-2a3t": "month division line day_type num_on_time_trips num_sched_trips "
    "terminal_on_time_performance",
    "6kq9-5ikh": "month branch_line otp am_peak pm_peak off_peak",
    "83hw-i6xw": "month branch_line otp am_peak pm_peak off_peak",
    "fccm-griq": "month day_time delayed_trains on_time_trips on_time_performance "
    "delayed_trains_with_boat on_time_trips_with_boat on_time_performance_with "
    "scheduled_trips incomplete_trips trip_complete_percentage",
}


def column_type(source: str, name: str) -> str:
    if name in {"date", "month", "transit_timestamp"}:
        return "calendar_date"
    if name == "georeference":
        return "point"
    if name in {
        "transit_mode",
        "station_complex_id",
        "station_complex",
        "borough",
        "payment_method",
        "fare_class_category",
        "bus_route",
        "mode",
        "agency",
        "division",
        "line",
        "period",
        "trip_type",
        "route_id",
        "reporting_category",
        "category",
        "branch_line",
        "day_time",
        "incomplete_trips",
        "trip_complete_percentage",
    } or (source == "83hw-i6xw" and name in {"am_peak", "pm_peak"}):
        return "text"
    return "number"


def validate(source: str, info: dict) -> None:
    columns = info["columns"]
    profile = columns[0]["cachedContents"]
    if not (
        info["id"] == source
        and info["name"].startswith("MTA ")
        and info["viewType"] == "tabular"
        and info["publicationStage"] == "published"
        and info["metadata"]["custom_fields"]["Dataset Information"]["Agency"]
        == "Metropolitan Transportation Authority"
        and [c["fieldName"] for c in columns] == COLUMNS[source].split()
        and all(c["dataTypeName"] == column_type(source, c["fieldName"]) for c in columns)
        and int(profile["null"]) == 0
        and int(profile["count"]) > 0
        and date.fromisoformat(profile["smallest"][:10])
        <= FIRST
        <= date.fromisoformat(profile["largest"][:10])
    ):
        raise ValueError(
            f"{source} identity, schema or time period changed; review official metadata"
        )


def metadata(sources: tuple[str, ...]) -> dict:
    def get(source: str) -> tuple[str, dict]:
        url = f"{DOMAIN}/api/views/{source}.json"
        info = httpx.get(url, timeout=45).raise_for_status().json()
        validate(source, info)
        return source, info

    with ThreadPoolExecutor(max_workers=3) as pool:
        return dict(pool.map(get, sources))


def download_small(folder: Path) -> None:
    def get(source: str) -> None:
        key = COLUMNS[source].split()[0]
        fetch(
            folder,
            source + "-rows",
            source,
            {
                "$select": COLUMNS[source].replace(" ", ","),
                "$where": f"{key} >= '{FIRST}'",
                "$order": f"{key},:id",
                "$limit": "1000000",
            },
        )
        fetch(
            folder,
            source + "-check",
            source,
            {
                "$select": key + ",count(*) as raw_rows",
                "$where": f"{key} >= '{FIRST}'",
                "$group": key,
                "$order": key,
                "$limit": "1000000",
            },
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(get, SMALL))


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def digest(file: Path) -> str:
    with file.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def store(file: Path, data: dict) -> None:
    tmp = file.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, sort_keys=True, indent=2) + "\n")
    tmp.replace(file)


def capacity(folder: Path) -> None:
    if shutil.disk_usage(folder).free < 2 * 1024**3:
        raise OSError("Need 2 GiB free for staging, DuckDB and safety margin")


def fetch(folder: Path, name: str, source: str, query: dict[str, str]) -> dict:
    """Each complete partition has an acquisition receipt; restart only unfinished ones."""
    file = folder / f"{name}.csv.gz"
    receipt = folder / f"{name}.json"
    url = f"{DOMAIN}/resource/{source}.csv"
    if receipt.exists():
        data = json.loads(receipt.read_text())
        if (
            data.get("query") != query
            or data.get("url") != url
            or not file.is_file()
            or data.get("sha256") != digest(file)
        ):
            raise ValueError(f"Invalid staged receipt {name}")
        return data
    capacity(folder)
    tmp = file.with_suffix(".part")
    started = time.monotonic()
    for attempt in range(4):
        try:
            with httpx.stream(
                "GET",
                url,
                params=query,
                timeout=httpx.Timeout(180, connect=15),
                headers={"Accept-Encoding": "gzip"},
            ) as response:
                response.raise_for_status()
                if "text/csv" not in response.headers.get("content-type", ""):
                    raise ValueError("Expected CSV from Socrata")
                # Preserve provider gzip when available rather than decode and recompress.
                if response.headers.get("content-encoding", "").lower() == "gzip":
                    with tmp.open("wb") as output:
                        for chunk in response.iter_raw(128 * 1024):
                            output.write(chunk)
                else:
                    with gzip.open(tmp, "wb", compresslevel=2) as output:
                        for chunk in response.iter_bytes(128 * 1024):
                            output.write(chunk)
                received = response.num_bytes_downloaded
                # Check through gzip trailer before treating a disconnected stream as resumable.
                with gzip.open(tmp) as stream:
                    if not stream.readline(8192).endswith(b"\n"):
                        raise ValueError("Expected a CSV header")
                    while stream.read(1024 * 1024):
                        pass
            break
        except httpx.HTTPError as exc:
            code = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else 0
            if attempt == 3 or (code and code < 500 and code not in (408, 429)):
                raise
            retry = exc.response.headers.get("retry-after", "") if code else ""
            time.sleep(
                max(int(retry) if retry.isdigit() else 0, (60 if code == 429 else 3) * 2**attempt)
            )
    tmp.replace(file)
    data = dict(
        url=url,
        query=query,
        acquired=now(),
        sha256=digest(file),
        bytes=file.stat().st_size,
        received=received,
        seconds=round(time.monotonic() - started, 3),
    )
    store(receipt, data)
    print(name, data["received"], data["seconds"], flush=True)
    return data


def hourly_query(source: str, start: date) -> dict[str, str]:
    end = (start + timedelta(days=32)).replace(day=1)
    key = "transit_mode,station_complex_id" if source == SUBWAY else "bus_route"
    grain = "transit_timestamp," + key
    return {
        "$select": grain
        + ",sum(ridership) as ridership,sum(transfers) as transfers,count(*) as raw_rows",
        "$where": f"transit_timestamp >= '{start}' AND transit_timestamp < '{end}'",
        "$group": grain,
        "$order": grain,
        "$limit": "1000000",
    }


def months(last: date) -> list[date]:
    start = FIRST
    result = []
    while start <= last:
        result.append(start)
        start = (start + timedelta(days=32)).replace(day=1)
    return result


def download_samples(folder: Path, info: dict) -> None:
    # Independent, fare-level spot check; do not use another group of the same shape.
    for source in HOURLY:
        last = info[source]["columns"][0]["cachedContents"]["largest"][:10]
        key = "transit_mode,station_complex_id" if source == SUBWAY else "bus_route"
        fetch(
            folder,
            source + "-sample",
            source,
            {
                "$select": key + ",payment_method,fare_class_category,ridership,transfers",
                "$where": f"transit_timestamp = '{last}T08:00:00'",
                "$order": key + ",:id",
                "$limit": "1000000",
            },
        )


def download_stations(folder: Path, info: dict) -> None:
    # A reference snapshot, not a historical name crosswalk. Retain retired ID facts too.
    end = info[SUBWAY]["columns"][0]["cachedContents"]["largest"][:10]
    start = date.fromisoformat(end).replace(day=1)
    key = "station_complex_id,transit_mode,station_complex,borough,latitude,longitude"
    fetch(
        folder,
        SUBWAY + "-stations",
        SUBWAY,
        {
            "$select": key
            + ",min(transit_timestamp) as first_seen,max(transit_timestamp) as last_seen",
            "$where": hourly_query(SUBWAY, start)["$where"],
            "$group": key,
            "$order": key,
            "$limit": "1000000",
        },
    )


def download_hourly(folder: Path, metadata: dict) -> None:
    jobs = []
    for source in HOURLY:
        end = metadata[source]["columns"][0]["cachedContents"]["largest"]
        for month in months(date.fromisoformat(end[:10])):
            jobs.append(
                (folder, source + "-" + str(month)[:7], source, hourly_query(source, month))
            )
    # One statement per calendar partition. The ceiling must never be reached.
    jobs.sort(key=lambda item: item[1][-7:], reverse=True)
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(fetch, *args) for args in jobs]
        try:
            for done in as_completed(futures):
                done.result()
        finally:
            for pending in futures:
                pending.cancel()
