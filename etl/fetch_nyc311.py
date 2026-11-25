"""Acquire a minimized, budgeted Socrata interval. Never resume by filename/mtime."""

import argparse
import csv
import hashlib
import io
import json
import os
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from etl.acquisition_budget import reserve
from etl.month_scope import MONTH_BYTES, Month

BASE = "https://data.cityofnewyork.us/resource/erm2-nwe9.csv"
SOURCE = "nyc-open-data:erm2-nwe9"
VERSION = "nyc311-v2-point-wgs84"
FIELDS = (
    "unique_key",
    "created_date",
    "closed_date",
    "resolution_action_updated_date",
    "agency",
    "agency_name",
    "complaint_type",
    "descriptor",
    "status",
    "borough",
    "community_board",
    "incident_zip",
    "open_data_channel_type",
    "longitude",
    "latitude",
    "location",
    "portal_updated_at",
)
SELECT = ",".join((*FIELDS[:-1], ":updated_at as portal_updated_at"))
MAX_BYTES = 4 * 1024 * 1024
MAX_ROWS = 5000
MAX_CAPTURE_BYTES = 64 * 1024 * 1024
MAX_PAGES = 128


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def canonical(obj: Any) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def atomic(path: Path, data: bytes) -> None:
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
        try:
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
            tmp.close()
            name.replace(path)
            fd = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
        finally:
            name.unlink(missing_ok=True)


def request(query: dict[str, str], *, month: Month | None = None) -> bytes:
    url = BASE + "?" + urllib.parse.urlencode(query)
    for attempt in range(3):
        if query.get("$select") == SELECT:
            if month is None:
                reserve(int(query["$limit"]))
            else:
                reserve(int(query["$limit"]), scope=(month.index, digest(canonical(query))))
        try:
            with urllib.request.urlopen(
                urllib.request.Request(url, headers={"User-Agent": "CityQuery-course/2"}),
                timeout=25,
            ) as r:
                data = r.read(MAX_BYTES + 1)
                if len(data) > MAX_BYTES or (
                    r.headers.get("Content-Length")
                    and len(data) != int(r.headers["Content-Length"])
                ):
                    raise ValueError("page exceeds byte budget or incomplete transport")
                return data
        except OSError as exc:
            code = exc.code if isinstance(exc, urllib.error.HTTPError) else None
            if attempt == 2 or (code is not None and 400 <= code < 500 and code not in (408, 429)):
                reason = f"HTTP {code}" if code is not None else type(exc).__name__
                raise RuntimeError(f"official source unavailable ({reason})") from None
            time.sleep(1 + attempt)
    raise AssertionError


def records(data: bytes, fields: tuple[str, ...] = FIELDS) -> list[dict[str, str]]:
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    if next(rows, None) != list(fields):
        raise ValueError("unexpected CSV projection")
    return [dict(zip(fields, row, strict=True)) for row in rows]


def quoted(s: str) -> str:
    return "'" + s.replace("'", "''") + "'"


def spec(start: str, end: str, clock: str, cap: int, size: int) -> dict:
    if clock not in ("created_date", ":updated_at") or not (
        type(size) is int
        and type(cap) is int
        and 1 <= size <= 1000
        and 1 <= cap <= min(MAX_ROWS, size * MAX_PAGES)
    ):
        raise ValueError("invalid interval clock or budget")
    a, b = map(datetime.fromisoformat, (start, end))
    if (
        (a.tzinfo is None) != (clock == "created_date")
        or (b.tzinfo is None) != (clock == "created_date")
        or not a < b
    ):
        raise ValueError("invalid half-open interval or clock offset")
    if clock == ":updated_at":
        a, b = a.astimezone(UTC), b.astimezone(UTC)
    return dict(
        source=SOURCE,
        endpoint=BASE,
        version=VERSION,
        clock=clock,
        start=a.isoformat(),
        end=b.isoformat(),
        cap=cap,
        page_size=size,
    )


def query(s: dict, after: list[str] | None = None, limit: int | None = None) -> dict[str, str]:
    t = s["clock"]
    where = f"{t} >= {quoted(s['start'])} AND {t} < {quoted(s['end'])}"
    if limit is None:
        return {"$select": "count(*) as n", "$where": where}
    if after:
        ts, key = map(quoted, after)
        where += f" AND ({t} > {ts} OR ({t} = {ts} AND unique_key > {key}))"
    return {"$select": SELECT, "$where": where, "$order": f"{t},unique_key", "$limit": str(limit)}


def inspect_page(s: dict, rows: list[dict], after: list[str] | None) -> list[str]:
    field = "created_date" if s["clock"] == "created_date" else "portal_updated_at"
    a, b = map(datetime.fromisoformat, (s["start"], s["end"]))
    anchor = (datetime.fromisoformat(after[0]), after[1]) if after else None
    previous = None
    for row in rows:
        key = (datetime.fromisoformat(row[field]), row["unique_key"])
        if not a <= key[0] < b or (anchor and key <= anchor) or (previous and key < previous):
            raise ValueError("invalid keyset page")
        previous = key
    return [rows[-1][field], rows[-1]["unique_key"]]


def verified(root: Path, *, complete: bool = True, month: Month | None = None) -> dict:
    m = json.loads((root / "manifest.json").read_bytes())
    s = m["spec"]
    UUID(m["capture"])
    if month is not None:
        month.bind(root, s)
        if m["source_count"] != s["cap"]:
            raise ValueError("source count drift")
    elif s != spec(s["start"], s["end"], s["clock"], s["cap"], s["page_size"]):
        raise ValueError("unrecognized capture spec")
    if m["count_query"] != query(s):
        raise ValueError("unrecognized manifest or mapping")
    expected = m["source_count"]
    total = 0
    after = None
    if type(expected) is not int or expected < 0:
        raise ValueError("invalid source count")
    if sum(p["bytes"] for p in m["pages"]) > (MONTH_BYTES if month else MAX_CAPTURE_BYTES):
        raise ValueError("capture exceeds byte budget")
    for i, p in enumerate(m["pages"]):
        n = min(expected - total, s["cap"] - total, s["page_size"])
        if n <= 0 or p["file"] != f"page-{i:04}.csv" or p["query"] != query(s, after, n):
            raise ValueError("invalid page chain")
        path = root / p["file"]
        if path.is_symlink() or path.stat().st_size > MAX_BYTES:
            raise ValueError("invalid part")
        data = path.read_bytes()
        rows = records(data)
        if (
            len(rows) != n
            or p["rows"] != n
            or p["bytes"] != len(data)
            or digest(data) != p["sha256"]
        ):
            raise ValueError("part integrity failure; recover into a fresh directory")
        observed = datetime.fromisoformat(p["observed_at"])
        if observed.utcoffset() != UTC.utcoffset(observed):
            raise ValueError("original UTC instant required")
        after = inspect_page(s, rows, after)
        if after != p["last"] or p["first"] != [
            rows[0]["created_date" if s["clock"] == "created_date" else "portal_updated_at"],
            rows[0]["unique_key"],
        ]:
            raise ValueError("page boundary mismatch")
        total += n
    done = total == min(expected, s["cap"])
    if m["complete"] != done or (complete and not done) or m["truncated"] != (expected > s["cap"]):
        raise ValueError("incomplete or inconsistent capture")
    return m


def acquire(
    root: Path, s: dict, *, month: Month | None = None, guard: Callable[[], None] | None = None
) -> dict:
    if month is not None:
        month.bind(root, s)
        if guard is None:
            raise ValueError("missing resource gate")
    elif s != spec(s["start"], s["end"], s["clock"], s["cap"], s["page_size"]):
        raise ValueError("invalid pilot authorization")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    manifest = root / "manifest.json"
    # Only one writer per capture (Linux/WSL). Refuse to adopt legacy parts.
    import fcntl

    with (root / ".capture.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if manifest.exists():
            m = verified(root, complete=False, month=month)
            if s != m["spec"]:
                raise ValueError("capture parameters changed")
        else:
            if any(p.name != ".capture.lock" for p in root.iterdir()):
                raise ValueError("not an empty capture directory")
            counts = records(request(query(s)), ("n",))
            (count_row,) = counts
            expected = int(count_row["n"])
            if month and expected != s["cap"]:
                raise ValueError("source count drift before capture")
            if expected < 0:
                raise ValueError("invalid count")
            m = dict(
                capture=str(uuid4()),
                spec=s,
                count_query=query(s),
                source_count=expected,
                pages=[],
                complete=expected == 0,
                truncated=expected > s["cap"],
            )
            atomic(manifest, canonical(m))
        target = min(m["source_count"], s["cap"])
        total = sum(p["rows"] for p in m["pages"])
        while total < target:
            n = min(s["page_size"], target - total)
            after = m["pages"][-1]["last"] if total else None
            q = query(s, after, n)
            if guard:
                guard()
            data = request(q, month=month) if month else request(q)
            if sum(p["bytes"] for p in m["pages"]) + len(data) > (
                MONTH_BYTES if month else MAX_CAPTURE_BYTES
            ):
                raise ValueError("capture exceeds byte budget")
            observed = datetime.now(UTC).isoformat()
            rows = records(data)
            if len(rows) != n:
                raise ValueError("count changed or short response; do not advance")
            last = inspect_page(s, rows, after)
            name = f"page-{len(m['pages']):04}.csv"
            p = dict(
                file=name,
                query=q,
                observed_at=observed,
                rows=n,
                bytes=len(data),
                sha256=digest(data),
                last=last,
                first=[
                    rows[0][
                        "created_date" if s["clock"] == "created_date" else "portal_updated_at"
                    ],
                    rows[0]["unique_key"],
                ],
            )
            atomic(root / name, data)
            total += n
            m["pages"].append(p)
            m["complete"] = total == target
            atomic(manifest, canonical(m))
        return verified(root, month=month)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    for arg in ("start", "end", "out"):
        parser.add_argument("--" + arg, required=True)
    parser.add_argument("--clock", choices=("created_date", ":updated_at"), default="created_date")
    parser.add_argument("--max-records", type=int, required=True)
    parser.add_argument("--page-size", type=int, default=500)
    a = parser.parse_args()
    m = acquire(Path(a.out), spec(a.start, a.end, a.clock, a.max_records, a.page_size))
    print(json.dumps({k: m[k] for k in ("capture", "source_count", "complete", "truncated")}))


if __name__ == "__main__":
    main()
