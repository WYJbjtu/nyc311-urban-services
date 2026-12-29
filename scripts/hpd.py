"""Acquire a bounded HPD edition; build can be repeated entirely offline.

Only this projection may leave the Socrata server. Never fetch NOVDescription:
it can contain apartment information even when the Apartment column is omitted.
"""

import argparse
import csv
import gzip
import hashlib
import io
import json
import os
import time
from datetime import UTC, date, datetime
from pathlib import Path
from urllib.parse import quote

import httpx

from backend.app.local_paths import DATA

ROOT = DATA / "ai/hpd"
SITE = "https://data.cityofnewyork.us"
LEGACY_END = "2025-11-01"


def cohort(end: str) -> str:
    if not "2025-01-01" < end <= "2027-01-01" or date.fromisoformat(end).isoformat() != end:
        raise ValueError("Outside authorized HPD scope")
    return f"novissueddate >= '2025-01-01T00:00:00' AND novissueddate < '{end}T00:00:00'"


WHERE = cohort(LEGACY_END)
V, B = "wvxf-dwi5", "kj4p-ruqc"
FIELDS = {
    V: (
        "violationid,buildingid,boroid,class,inspectiondate,approveddate,novissueddate,"
        "ordernumber,novtype,currentstatusid,currentstatus,currentstatusdate,"
        "violationstatus,communityboard,bin,bbl"
    ).split(","),
    B: "buildingid,boroid,bin,block,lot,communityboard,censustract,lifecycle,recordstatusid".split(
        ","
    ),
}
DICTIONARY = {V: "violations.xlsx", B: "buildings.pdf"}
PAGE = 50000


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def sha(path: Path) -> str:
    with path.open("rb") as fp:
        return hashlib.file_digest(fp, "sha256").hexdigest()


def save(path: Path, body: bytes | dict) -> None:
    temp = path.with_suffix(path.suffix + ".part")
    temp.write_bytes(json.dumps(body, indent=2).encode() if isinstance(body, dict) else body)
    temp.replace(path)


def get(client: httpx.Client, target: str, **params: str) -> httpx.Response:
    for wait in (2, 5, 15, None):
        try:
            response = client.get(SITE + target, params=params)
            response.raise_for_status()
            return response
        except httpx.HTTPStatusError as exc:
            if wait is None or (exc.response.status_code < 500 and exc.response.status_code != 429):
                raise
            retry = exc.response.headers.get("retry-after", "")
            if retry.isdecimal():
                wait = max(wait, int(retry))
        except httpx.TransportError:
            if wait is None:
                raise
        print("Transient source failure; retry after", wait, flush=True)
        time.sleep(wait)
    raise RuntimeError("No source response")


def schema(source: str, meta: dict) -> dict:
    columns = {c["fieldName"]: c for c in meta["columns"]}
    if meta["id"] != source or any(x not in columns for x in FIELDS[source]):
        raise ValueError("Unexpected dataset or missing columns")
    selected = {
        x: {k: columns[x].get(k) for k in ("name", "description", "dataTypeName")}
        for x in FIELDS[source]
    }
    for name, col in selected.items():
        numeric = name in {"violationid", "buildingid", "boroid", "currentstatusid"} or (
            source == B and name in {"bin", "block", "lot", "communityboard", "recordstatusid"}
        )
        expected = "number" if numeric else ("calendar_date" if name.endswith("date") else "text")
        if col["dataTypeName"] != expected:
            raise ValueError("Changed schema: " + name)
    return selected


def inspect(client: httpx.Client, folder: Path, source: str) -> dict:
    view = f"/api/views/{source}"
    meta = get(client, view).json()
    selected = schema(source, meta)
    suffix = Path(DICTIONARY[source]).suffix
    (attachment,) = (
        a for a in meta["metadata"]["attachments"] if a["filename"].lower().endswith(suffix)
    )
    file = folder / DICTIONARY[source]
    url = view + "/files/" + quote(attachment["assetId"], safe="")
    response = get(client, url, download="true", filename=attachment["filename"])
    if not response.content.startswith(b"PK" if source == V else b"%PDF"):
        raise ValueError("Unexpected HPD dictionary")
    save(file, response.content)
    return dict(
        source=source,
        name=meta["name"],
        rowsUpdatedAt=meta["rowsUpdatedAt"],
        columns=selected,
        # Persist the stable public NYC URL, not a short-lived signed redirect.
        dictionary_url=SITE + url,
        dictionary_sha256=sha(file),
        fields=FIELDS[source],
        where=WHERE if source == V else "",
    )


def query(
    client: httpx.Client,
    source: str,
    select: str,
    *,
    after: int | None = None,
    page: bool = False,
    end: str = LEGACY_END,
) -> httpx.Response:
    filters = [cohort(end)] if source == V else []
    key = FIELDS[source][0]
    params = {"$select": select}
    if page:
        params.update({"$order": key + " ASC", "$limit": str(PAGE)})
        if after is not None:
            filters.append(f"{key} > {after}")
    if filters:
        params["$where"] = " AND ".join(filters)
    ext = "csv" if page else "json"
    return get(client, f"/resource/{source}.{ext}", **params)


def count(client: httpx.Client, source: str, end: str = LEGACY_END) -> dict:
    key = FIELDS[source][0]
    r = query(client, source, f"count(*),count(distinct {key}),min({key}),max({key})", end=end)
    (row,) = r.json()
    total = int(row["count"])
    if not total or total != int(row["count_distinct_" + key]):
        raise ValueError("Nonunique or empty source")
    return dict(
        count=total,
        distinct=total,
        minimum=int(row["min_" + key]),
        maximum=int(row["max_" + key]),
        observed_at=now(),
        source_modified=r.headers["last-modified"],
        server_date=r.headers.get("date"),
    )


def signature(check: dict) -> tuple:
    return tuple(check[k] for k in ("count", "distinct", "minimum", "maximum", "source_modified"))


def scan(
    source: str, data: bytes, after: int | None, end: str = LEGACY_END
) -> tuple[int, int, int]:
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    fields = FIELDS[source]
    if next(rows) != fields:
        raise ValueError("Projection mismatch")
    first = None
    n = 0
    for row in rows:
        if len(row) != len(fields):
            raise ValueError("Ragged record")
        k = int(row[0])
        if after is not None and k <= after:
            raise ValueError("Nonmonotone or duplicate key")
        if source == V and not "2025-01-01" <= row[6] < end:
            raise ValueError("Out of cohort")
        if not n:
            first = k
        after = k
        n += 1
    if not n or first is None or after is None:
        raise ValueError("Short source: no next row")
    return n, first, after


def verify(folder: Path, source: str, entry: dict, end: str = LEGACY_END) -> tuple[int, int | None]:
    if (
        entry["source"] != source
        or entry["fields"] != FIELDS[source]
        or entry["where"] != (cohort(end) if source == V else "")
        or sha(folder / DICTIONARY[source]) != entry["dictionary_sha256"]
    ):
        raise ValueError("Unrecognized definition or dictionary")
    before = entry["before"]
    n, last = 0, None
    for i, p in enumerate(entry["pages"]):
        file = folder / f"{source}-{i:04}.csv.gz"
        if sha(file) != p["sha256"] or p["source_modified"] != before["source_modified"]:
            raise ValueError("Changed artifact or source revision")
        data = gzip.decompress(file.read_bytes())
        size, first, last = scan(source, data, last, end)
        if (size, first, last, hashlib.sha256(data).hexdigest()) != (
            p["rows"],
            p["first"],
            p["last"],
            p["csv_sha256"],
        ) or (not i and first != before["minimum"]):
            raise ValueError("Page metadata mismatch")
        n += size
    if n > before["count"] or (n == before["count"] and last != before["maximum"]):
        raise ValueError("Changed bounds")
    if "after" in entry and (
        signature(before) != signature(entry["after"]) or n != before["count"]
    ):
        raise ValueError("Failed reconciliation")
    return n, last


def acquire(folder: Path, end: str = LEGACY_END) -> None:
    folder.mkdir(exist_ok=True, parents=True)
    manifest = folder / "manifest.json"
    with httpx.Client(
        timeout=httpx.Timeout(110, connect=12),
        follow_redirects=True,
        headers={
            "User-Agent": "CityQuery-AI/2C (NYC public aggregate research)",
            "Accept-Encoding": "gzip",
        },
    ) as client:
        if manifest.exists():
            state = json.loads(manifest.read_bytes())
            for src in FIELDS:
                entry = state[src]
                verify(folder, src, entry, end)
                if "after" not in entry:
                    entry.setdefault("resume_checks", []).append(count(client, src, end))
                    save(manifest, state)
                    if signature(entry["before"]) != signature(entry["resume_checks"][-1]):
                        raise ValueError(
                            "Source changed; retain this run and choose a fresh edition"
                        )
        else:
            state = {}
            for src in FIELDS:
                info = inspect(client, folder, src)
                if src == V:
                    info["where"] = cohort(end)
                state[src] = {**info, "before": count(client, src, end), "pages": []}
                print(src, "preflight", state[src]["before"], flush=True)
            save(manifest, state)
        for src in (B, V):
            entry = state[src]
            if "after" in entry:
                continue
            n, last = verify(folder, src, entry, end)
            before = entry["before"]
            while n < before["count"]:
                started = now()
                r = query(client, src, ",".join(FIELDS[src]), after=last, page=True, end=end)
                observed = now()
                if r.headers.get("last-modified") != before["source_modified"]:
                    entry["revision_conflict"] = {
                        "at": observed,
                        "source_modified": r.headers.get("last-modified"),
                    }
                    save(manifest, state)
                    raise ValueError("Source changed during paging. Start a new edition.")
                size, first, last = scan(src, r.content, last, end)
                if size != min(PAGE, before["count"] - n) or (not n and first != before["minimum"]):
                    raise ValueError("Unexpected page size or starting key")
                file = folder / f"{src}-{len(entry['pages']):04}.csv.gz"
                save(file, gzip.compress(r.content, compresslevel=5, mtime=0))
                entry["pages"].append(
                    dict(
                        rows=size,
                        first=first,
                        last=last,
                        started=started,
                        observed_at=observed,
                        server_date=r.headers.get("date"),
                        source_modified=r.headers["last-modified"],
                        transfer_bytes=r.num_bytes_downloaded,
                        csv_bytes=len(r.content),
                        sha256=sha(file),
                        csv_sha256=hashlib.sha256(r.content).hexdigest(),
                    )
                )
                save(manifest, state)
                n += size
                print(src, n, "/", before["count"], observed, flush=True)
            entry["after"] = count(client, src, end)
            save(manifest, state)
            verify(folder, src, entry, end)
            print(src, "reconciled", n, flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["acquire", "build"])
    parser.add_argument(
        "edition", type=lambda s: datetime.strptime(s, "%Y%m%dT%H%M%SZ").strftime("%Y%m%dT%H%M%SZ")
    )
    args = parser.parse_args()
    os.umask(0o077)
    folder = ROOT / args.edition
    if args.command == "acquire":
        acquire(folder)
    else:
        from scripts.hpd_build import build

        build(folder)


if __name__ == "__main__":
    main()
