"""Research-only, calendar scoped, projected NYC Open Data capture. No database access."""

import csv
import io
import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from backend.app.db.edition import POINTER, ROOT, directory, resolve, sha256
from etl.fetch_nyc311 import BASE, FIELDS, SELECT, atomic, canonical, digest, query

VIEW = "https://data.cityofnewyork.us/api/views/erm2-nwe9"
START = "2025-01-01T00:00:00"
NY = ZoneInfo("America/New_York")
PAGE = 50000
MIB = 1024**2
DICTIONARY = "c5cc6926-45bb-4af3-8aab-0ee6a29bcf4d"


def now() -> str:
    return datetime.now(UTC).isoformat()


def capacity(total: int) -> dict:
    # 600 bytes/row with headroom for working copies, joins and spill; no PG/WAL writes.
    paths = [ROOT, *(p for p in map(Path, ["/mnt/c", "/mnt/d", "/mnt/e"]) if p.is_mount())]
    free = min(shutil.disk_usage(p).free for p in paths)
    ram = int(Path("/proc/meminfo").read_text().split("MemAvailable:")[1].split()[0]) * 1024
    if total <= 0 or free < 5 * total * 600 + 10 * 1024 * MIB or ram < 3500 * MIB:
        raise RuntimeError("Insufficient capacity or empty source")
    return dict(
        min_free=free,
        available_memory=ram,
        estimated_transfer=total * 360,
        working_reserve=total * 3000,
        page_rows=PAGE,
        approved_population=total,
    )


def get(client: httpx.Client, url: str, params: dict | None = None) -> bytes:
    for attempt in range(7):
        delay = 2**attempt
        try:
            with client.stream("GET", url, params=params) as response:
                if response.status_code in (408, 429, 500, 502, 503, 504):
                    retry = response.headers.get("Retry-After", "")
                    delay = max(
                        delay,
                        int(retry)
                        if retry.isdecimal()
                        else 60
                        if response.status_code == 429
                        else 0,
                    )
                else:
                    response.raise_for_status()
                    out = io.BytesIO()
                    for block in response.iter_bytes(65536):
                        if out.tell() + len(block) > 48 * MIB:
                            raise ValueError("oversize source page")
                        out.write(block)
                    return out.getvalue()
        except httpx.TransportError:
            pass
        if attempt < 6:
            time.sleep(delay)
    raise RuntimeError("Source unavailable. Resume from last verified page.")


def months(client: httpx.Client, end: str) -> list[dict]:
    col = "date_trunc_ym(created_date)"
    return json.loads(
        get(
            client,
            BASE.replace(".csv", ".json"),
            {
                "$select": (
                    f"{col} as month,count(*) as n,min(created_date) as first,"
                    "max(created_date) as last,max(:updated_at) as revised"
                ),
                "$group": col,
                "$order": "month",
                "$where": f"created_date >= '{START}' AND created_date < '{end}'",
            },
        )
    )


def inspect(data: bytes, spec: dict, previous: list[str] | None, size: int) -> list[str]:
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    if next(rows, None) != list(FIELDS):
        raise ValueError("source projection changed")
    count = 0
    for row in rows:
        if len(row) != len(FIELDS) or not row[0] or not row[0].isascii() or not row[0].isdigit():
            raise ValueError("invalid source identity or shape")
        key = [row[1], row[0]]
        if (previous and key <= previous) or not spec["start"] <= row[1] < spec["end"]:
            raise ValueError("unordered or out-of-scope page")
        previous = key
        count += 1
    if count != size or not previous:
        raise ValueError(f"incomplete response: {count}/{size}")
    return previous


def delta_plan(client: httpx.Client, member: dict, spec: dict, prior: dict) -> dict:
    """Overlap the previous provider watermark, not the last creation date."""
    month = member["month"][:7]
    if month not in prior.get("manifests", {}):
        return {}
    base = directory(prior["release"])
    ledger = base / f"{month}.json"
    if sha256(ledger) != prior["manifests"][month]:
        raise ValueError("Untrusted delta parent")
    before = json.loads(ledger.read_bytes())["source"]
    if int(before["n"]) > int(member["n"]) or before["revised"] > member["revised"]:
        return {}  # detectable removals or clock reset: replace the whole partition
    since = datetime.fromisoformat(before["revised"]) - timedelta(days=1)
    condition = f" AND :updated_at >= '{since.isoformat(timespec='milliseconds')}'"
    summary = query(spec)
    summary["$where"] += condition
    n = int(json.loads(get(client, BASE.replace(".csv", ".json"), summary))[0]["n"])
    if n < int(member["n"]) - int(before["n"]) or n >= int(member["n"]):
        return {}
    proof = json.loads((base / f"{month}.stage.json").read_bytes())
    if proof["manifest"] != prior["manifests"][month] or proof["sha256"] != sha256(
        base / f"{month}.parquet"
    ):
        raise ValueError("Unverified parent batch")
    spec["cap"] = n
    spec["condition"] = condition
    return {"base": {"release": prior["release"], "sha256": proof["sha256"]}}


def partition(
    client: httpx.Client,
    folder: Path,
    total: int,
    member: dict,
    end: str,
    prior: dict | None = None,
) -> None:
    month = member["month"][:7]
    start = date.fromisoformat(month + "-01")
    stop = (start + timedelta(days=32)).replace(day=1)
    spec = {
        "start": start.isoformat() + "T00:00:00",
        "end": min(end, stop.isoformat() + "T00:00:00"),
        "clock": "created_date",
        "cap": int(member["n"]),
        "page_size": PAGE,
    }
    ledger = folder / f"{month}.json"
    # Persist the parent and filter even when the selected delta is empty.
    base = delta_plan(client, member, spec, prior) if prior else {}
    plan = {"spec": spec, "source": member, "projection": SELECT, **base}
    saved = json.loads(ledger.read_bytes()) if ledger.exists() else {**plan, "pages": []}
    if not ledger.exists():
        atomic(ledger, canonical(saved))
    if {k: v for k, v in saved.items() if k != "pages"} != plan:
        raise ValueError("checkpoint plan mismatch")
    n = 0
    after = None
    for index, offset in enumerate(range(0, spec["cap"], PAGE)):
        capacity(total)
        size = min(PAGE, spec["cap"] - offset)
        params = query(spec, after, size)
        params["$where"] += spec.get("condition", "")
        file = folder / f"{month}-{index:03}.csv"
        fresh = index >= len(saved["pages"])
        if fresh:
            data = get(client, BASE, params)
        else:
            data = file.read_bytes()
        sha = digest(data)
        cursor = inspect(data, spec, after, size)
        item = dict(
            file=file.name,
            sha256=sha,
            bytes=len(data),
            rows=size,
            after=after,
            cursor=cursor,
            query_sha256=digest(canonical(params)),
        )
        if fresh:
            atomic(file, data)
            saved["pages"].append({**item, "observed": now()})
            atomic(ledger, canonical(saved))
            print(now(), month, index + 1, offset + size, spec["cap"], len(data), flush=True)
        elif any(saved["pages"][index][k] != v for k, v in item.items()):
            raise ValueError("corrupt checkpoint")
        after = cursor
        n += size
    if n != spec["cap"] or len(saved["pages"]) != (n + PAGE - 1) // PAGE:
        raise ValueError("capture count mismatch")
    if base:
        import duckdb

        parent = directory(base["base"]["release"]) / f"{month}.parquet"
        with duckdb.connect(config={"threads": 1, "memory_limit": "512MB"}) as db:
            db.read_parquet(str(parent)).create_view("previous")
            ids = "SELECT external_request_id FROM previous"
            if saved["pages"]:
                files = [str(folder / page["file"]) for page in saved["pages"]]
                db.read_csv(files, all_varchar=True, header=True).create_view("changed")
                ids += " UNION SELECT unique_key FROM changed"
            merged = db.execute(f"SELECT count(*) FROM ({ids})").fetchone()[0]
        if merged != int(member["n"]):
            # An update feed cannot identify disappeared keys. Keep the inconclusive
            # delta and retry this month alone using the full official population.
            rejected = folder / "superseded-deltas" / month
            rejected.mkdir(parents=True, exist_ok=True)
            # Retire the delta ledger first: an interrupted move must never make
            # a resumed full-month read trust an old delta checkpoint.
            ledger.replace(rejected / ledger.name)
            for item in saved["pages"]:
                (folder / item["file"]).replace(rejected / item["file"])
            partition(client, folder, total, member, end)


def source(client: httpx.Client) -> dict:
    meta = json.loads(get(client, VIEW + ".json"))
    columns = {c["fieldName"]: c["dataTypeName"] for c in meta["columns"]}
    if (
        meta["id"] != "erm2-nwe9"
        or not set(FIELDS[:-1]) <= columns.keys()
        or columns["unique_key"] != "text"
        or columns["created_date"] != "calendar_date"
        or DICTIONARY not in {a["assetId"] for a in meta["metadata"]["attachments"]}
    ):
        raise ValueError("new dictionary/schema requires review")
    return meta


def capture(check: bool = False) -> Path:
    os.umask(0o077)
    ROOT.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=100, headers={"User-Agent": "CityQuery-research/2E"}) as client:
        meta = source(client)
        folder = directory(str(int(meta["rowsUpdatedAt"])))
        print("official release", folder.name, flush=True)
        if check or (folder / "accepted.json").exists():
            return folder
        folder.mkdir(exist_ok=True)
        if not (ROOT / "dictionary.xlsx").exists():
            with httpx.Client(timeout=60, follow_redirects=True) as assets:
                atomic(
                    ROOT / "dictionary.xlsx",
                    get(assets, f"{VIEW}/files/{DICTIONARY}?download=true"),
                )
        path = folder / "scope.json"
        if not path.exists():
            end = (
                min(datetime.now(NY).date() + timedelta(days=1), date(2027, 1, 1)).isoformat()
                + "T00:00:00"
            )
            members = months(client, end)
            total = sum(int(m["n"]) for m in members)
            plan = dict(
                source=BASE,
                release=meta["rowsUpdatedAt"],
                started=now(),
                start=START,
                end=end,
                months=members,
                previous=json.loads(POINTER.read_bytes())["current"] if POINTER.exists() else None,
                capacity=capacity(total),
                dictionary=digest((ROOT / "dictionary.xlsx").read_bytes()),
            )
            atomic(folder / "metadata.json", canonical(meta))
            atomic(path, canonical(plan))
        plan = json.loads(path.read_bytes())
        total = plan["capacity"]["approved_population"]
        print(plan["capacity"], flush=True)
        if (
            plan["start"] != START
            or plan["end"] > "2027-01-01T00:00:00"
            or total != sum(int(m["n"]) for m in plan["months"])
        ):
            raise ValueError("invalid scope")
        prior = resolve(plan["previous"])[1] if plan.get("previous") else None
        with ThreadPoolExecutor(max_workers=3) as executor:
            jobs = [
                executor.submit(
                    partition,
                    client,
                    folder,
                    total,
                    row,
                    plan["end"],
                    None if (folder / "superseded-deltas" / row["month"][:7]).exists() else prior,
                )
                for row in plan["months"]
            ]
            try:
                for job in jobs:
                    job.result()
            finally:
                for job in jobs:
                    job.cancel()
        if (
            months(client, plan["end"]) != plan["months"]
            or source(client)["rowsUpdatedAt"] != plan["release"]
        ):
            raise ValueError("source changed mid-capture; cannot activate")
        atomic(
            folder / "captured.json",
            canonical({"checked": now(), "total": total, "plan": digest(path.read_bytes())}),
        )
        return folder


if __name__ == "__main__":
    capture()
