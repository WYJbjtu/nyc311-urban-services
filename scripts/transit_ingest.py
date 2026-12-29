"""Normalize without numeric inference on identifiers, clipping, or combining service days."""

import csv
import re
import shutil
from collections import defaultdict
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZipFile

import duckdb

from scripts.transit_sources import FEEDS, REFS

REQUIRED = {"agency", "stops", "routes", "trips", "stop_times"}
OPTIONAL = {
    "calendar",
    "calendar_dates",
    "frequencies",
    "feed_info",
    "shapes",
    "transfers",
    "pathways",
    "levels",
    "notes",
    "fare_rules",
    "fare_attributes",
}


def load(root: Path, db: duckdb.DuckDBPyConnection) -> None:
    fields: dict[str, list[str]] = defaultdict(list)
    # At acquisition only the SI Ferry included this optional table, with headers
    # but no records. Preserve an empty relation even if that publisher removes it.
    fields["frequencies"] = ["trip_id", "start_time", "end_time", "headway_secs", "exact_times"]
    db.execute("""CREATE TABLE frequencies(feed VARCHAR NOT NULL,trip_id VARCHAR,
        start_time VARCHAR,end_time VARCHAR,headway_secs VARCHAR,exact_times VARCHAR)""")
    with TemporaryDirectory(dir=root) as temp:
        source = Path(temp) / "table.csv"

        def append(table: str, feed: str, path: Path) -> None:
            with path.open(encoding="utf-8-sig", newline="") as file:
                header = next(csv.reader(file))
            if (
                not header
                or len(header) != len(set(header))
                or "feed" in header
                or any(not re.fullmatch("[a-z][a-z0-9_]{0,80}", h) for h in header)
            ):
                raise ValueError(f"Unexpected {table} header in {feed}")
            if not fields[table]:
                db.execute(f"CREATE TABLE {table} (feed VARCHAR NOT NULL)")
            for name in header:
                if name not in fields[table]:
                    db.execute(f'ALTER TABLE {table} ADD COLUMN "{name}" VARCHAR')
                    fields[table].append(name)
            columns = dict.fromkeys(header, "VARCHAR")
            db.execute(
                f"""INSERT INTO {table} BY NAME SELECT ? AS feed, * FROM read_csv(
                ?, columns=?, auto_detect=false, header=true, delim=',', quote='"', escape='"')""",
                [feed, str(path), columns],
            )

        for feed in FEEDS:
            print(f"Loading {feed}", flush=True)
            with ZipFile(root / "raw" / f"{feed}.zip") as archive:
                names = archive.namelist()
                if (
                    len(names) != len(set(names))
                    or sum(info.file_size for info in archive.infolist()) > 2 * 1024**3
                    or not all(f"{name}.txt" in names for name in REQUIRED)
                    or not {"calendar.txt", "calendar_dates.txt"}.intersection(names)
                ):
                    raise ValueError(f"Invalid {feed} GTFS archive")
                for table in sorted(REQUIRED | OPTIONAL):
                    name = f"{table}.txt"
                    if name not in names:
                        continue
                    with archive.open(name) as stream, source.open("wb") as file:
                        shutil.copyfileobj(stream, file, 1024**2)
                    append(table, feed, source)
        for table in REFS:
            append(table, "mta", root / "raw" / f"{table}.csv")


def ingest(root: Path) -> Path:
    target = root / "gtfs.duckdb"
    with TemporaryDirectory(dir=root) as temp:
        build = Path(temp) / target.name
        with closing(duckdb.connect(str(build))) as db:
            db.execute("SET threads=3; SET memory_limit='1700MB'")
            load(root, db)
        build.replace(target)
    return target
