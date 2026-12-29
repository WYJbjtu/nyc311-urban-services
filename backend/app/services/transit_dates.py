"""GTFS service-day selection, independent of the server's local timezone."""

import csv
import io
import json
import zipfile
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from email.utils import parsedate_to_datetime
from functools import lru_cache
from pathlib import Path
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
Service = tuple[str, str]


def departure(day: date, clock: str) -> int:
    """Return real seconds, refusing nonexistent or ambiguous wall times, not guessing a fold."""
    local = datetime.combine(day, time.fromisoformat(clock))
    instants = {
        int(epoch)
        for fold in (0, 1)
        if datetime.fromtimestamp(
            epoch := local.replace(tzinfo=NY, fold=fold).timestamp(), NY
        ).replace(tzinfo=None)
        == local
    }
    if len(instants) != 1:
        raise ValueError("Nonexistent or repeated New York time. Choose another departure.")
    return instants.pop()


def zero(day: date) -> int:
    # The GTFS origin is noon minus twelve *elapsed* hours, NOT civil midnight.
    return departure(day, "12:00") - 43_200


@dataclass(frozen=True)
class Calendar:
    weekly: list[tuple[Service, str, str, tuple[bool, ...]]]
    exceptions: dict[str, dict[Service, bool]]
    supplement: date | None

    def select(self, day: date, typical: bool) -> set[Service]:
        key = day.strftime("%Y%m%d")
        active = {
            pair
            for pair, start, end, flags in self.weekly
            if start <= key <= end and flags[day.weekday()]
        }
        for pair, add in self.exceptions.get(key, {}).items():
            (active.add if add else active.discard)(pair)
        assisted = (
            not typical
            and self.supplement is not None
            and 0 <= (day - self.supplement).days < 7
            and any(feed == "supplement" for feed, _ in active)
        )
        omit = "subway" if assisted else "supplement"
        return {p for p in active if p[0] != omit}


@lru_cache(maxsize=3)
def calendar(root: Path) -> Calendar:
    weekly = []
    exceptions = defaultdict(dict)
    stamp = None
    for path in sorted((root / "raw").glob("*.zip")):
        if path.stem == "supplement":
            receipt = json.loads(path.with_suffix(".zip.json").read_bytes())
            published = receipt.get("last_modified")
            stamp = (
                (
                    parsedate_to_datetime(published)
                    if published
                    else datetime.fromisoformat(receipt["acquired"])
                )
                .astimezone(NY)
                .date()
            )
        with zipfile.ZipFile(path) as archive:
            for member in ("calendar.txt", "calendar_dates.txt"):
                if member not in archive.namelist():
                    continue
                with archive.open(member) as raw:
                    for row in csv.DictReader(io.TextIOWrapper(raw, encoding="utf-8-sig")):
                        pair = (path.stem, row["service_id"].strip())
                        if member == "calendar.txt":
                            weekly.append(
                                (
                                    pair,
                                    row["start_date"],
                                    row["end_date"],
                                    tuple(row[d] == "1" for d in DAYS),
                                )
                            )
                        else:
                            exceptions[row["date"]][pair] = row["exception_type"] == "1"
    return Calendar(weekly, dict(exceptions), stamp)


def services(root: Path, day: date, typical: bool = False) -> set[Service]:
    return calendar(root).select(day, typical)


def service_offsets(root: Path, day: date, epoch: int, typical: bool) -> dict[Service, list[int]]:
    """Consider yesterday's late trips and tomorrow's early trips in the same elapsed clock."""
    offsets = defaultdict(list)
    for delta in (-1, 0, 1):
        when = day + timedelta(days=delta)
        for key in services(root, when, typical):
            offsets[key].append(zero(when) - epoch)
    return dict(offsets)
