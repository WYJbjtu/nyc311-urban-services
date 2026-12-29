"""Official static feeds only. Store original bytes; never unzip untrusted paths."""

import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path

import httpx

from backend.app.db.edition import sha256

MTA = "https://rrgtfsfeeds.s3.amazonaws.com/"
FEEDS = {
    "subway": ("Subway & Staten Island Railway", MTA + "gtfs_subway.zip"),
    "supplement": ("Subway & SIR · planned changes", MTA + "gtfs_supplemented.zip"),
    "bronx": ("NYCT Bus · Bronx", MTA + "gtfs_bx.zip"),
    "brooklyn": ("NYCT Bus · Brooklyn", MTA + "gtfs_b.zip"),
    "manhattan": ("NYCT Bus · Manhattan", MTA + "gtfs_m.zip"),
    "queens": ("NYCT Bus · Queens", MTA + "gtfs_q.zip"),
    "staten": ("NYCT Bus · Staten Island", MTA + "gtfs_si.zip"),
    "mtabs": ("MTA Bus Company", MTA + "gtfs_busco.zip"),
    "lirr": ("Long Island Rail Road", MTA + "gtfslirr.zip"),
    "mnr": ("Metro-North Railroad", MTA + "gtfsmnr.zip"),
    "siferry": (
        "Staten Island Ferry",
        "https://data.cityofnewyork.us/download/b57i-ri22/application%2Fx-zip-compressed",
    ),
    "ferry": ("NYC Ferry", "https://nycferry.connexionz.net/rtt/public/resource/gtfs.zip"),
}
REFS = {"stations": "39hk-dx4f", "complexes": "4ta5-wz5s", "entrances": "i9wp-a4ja"}
URLS = {f"{key}.zip": url for key, (_, url) in FEEDS.items()} | {
    f"{key}.csv": f"https://data.ny.gov/resource/{code}.csv?$limit=50000"
    for key, code in REFS.items()
}


def publish(path: Path, data: dict) -> None:
    temp = path.with_suffix(".tmp")
    with temp.open("w") as out:
        json.dump(data, out, sort_keys=True, indent=2)
        out.flush()
        os.fsync(out.fileno())
    temp.replace(path)


def acquire(root: Path) -> dict[str, dict]:
    raw = root / "raw"
    raw.mkdir(exist_ok=True)

    def download(name: str) -> tuple[str, dict]:
        path = raw / name
        record = raw / f"{name}.json"
        if record.exists() and path.exists():
            meta = json.loads(record.read_bytes())
            if meta["url"] == URLS[name] and sha256(path) == meta["sha256"]:
                return name, meta
        digest = hashlib.sha256()
        part = raw / f"{name}.part"
        try:
            with httpx.stream("GET", URLS[name], timeout=60, follow_redirects=True) as response:
                response.raise_for_status()
                with part.open("wb") as out:
                    for chunk in response.iter_bytes(256 * 1024):
                        if out.tell() + len(chunk) > 512 * 1024**2:
                            raise ValueError("Unexpected transit archive size")
                        out.write(chunk)
                        digest.update(chunk)
                    out.flush()
                    os.fsync(out.fileno())
                meta = {
                    "url": URLS[name],
                    "acquired": datetime.now(UTC).isoformat(),
                    "bytes": part.stat().st_size,
                    "sha256": digest.hexdigest(),
                    "last_modified": response.headers.get("last-modified"),
                    "etag": response.headers.get("etag"),
                }
                part.replace(path)
                publish(record, meta)
                print(name, meta["bytes"], flush=True)
                return name, meta
        except httpx.HTTPError as exc:
            print(name, type(exc).__name__, flush=True)
            return name, {"error": type(exc).__name__, "url": URLS[name]}

    with ThreadPoolExecutor(max_workers=4) as pool:
        return dict(pool.map(download, URLS))
