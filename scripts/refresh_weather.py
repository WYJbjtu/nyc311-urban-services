"""Explicit refresh of the coupled weather stores, with immutable, restartable inputs."""

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
from datetime import date, datetime
from zoneinfo import ZoneInfo

import httpx

from backend.app.ai.weather_store import POINTER, VERSIONS, edition_path
from scripts.weather import METADATA, digest, retry_transient, save


def indicator(client: httpx.Client, method: str, url: str) -> httpx.Response:
    for attempt in range(1, 4):
        try:
            return client.request(method, url).raise_for_status()
        except httpx.HTTPError as exc:
            retry_transient(exc, attempt)
    raise AssertionError("Unexpected retry state")


def available(*, cache: bool = False) -> dict:
    day = min(datetime.now(ZoneInfo("America/New_York")).date(), date(2026, 12, 31))
    listings = {}
    sources = {k: v for k, v in METADATA.items() if "ghcnd" in k}
    with httpx.Client(timeout=httpx.Timeout(40, connect=15)) as client:
        stamp = {}
        for name, url in sources.items():
            response = indicator(client, "HEAD", url)
            stamp[name] = response.headers["last-modified"]
        # Grid monthly files move from preliminary to scaled, and can be revised.
        for year in range(2025, day.year + 1):
            url = f"https://www.ncei.noaa.gov/data/nclimgrid-daily/access/averages/{year}/"
            index = indicator(client, "GET", url).content
            stamp[str(year)] = hashlib.sha256(index).hexdigest()
            listings[year] = index
    fingerprint = hashlib.sha256(json.dumps(stamp, sort_keys=True).encode()).hexdigest()[:16]
    key = f"{day}-{fingerprint}"
    if cache:
        root = edition_path(key)
        root.mkdir(parents=True, exist_ok=True)
        for year, data in listings.items():
            path = root / f"grid-{year}.html"
            if not path.exists():
                temp = path.with_suffix(".tmp")
                temp.write_bytes(data)
                temp.replace(path)
    return dict(key=key, indicators=stamp)


def reuse_metadata(current: str | None, info: dict) -> None:
    """Reuse only checksummed inventories confirmed unchanged by the provider."""
    old = edition_path(current) / "weather/raw"
    new = edition_path(info["key"]) / "weather/raw"
    new.mkdir(parents=True, exist_ok=True)
    for name in ("ghcnd-inventory.txt", "ghcnd-stations.txt"):
        previous = old / f"{name}.json"
        target = new / f"{name}.json"
        if not previous.is_file() or target.exists():
            continue
        record = json.loads(previous.read_bytes())
        if record["url"] != METADATA[name] or record["last_modified"] != info["indicators"][name]:
            continue
        if digest(old / name) != record["sha256"]:
            raise ValueError("Changed prior weather inventory")
        shutil.copyfile(old / name, new / name)
        save(target, record)


def run(key: str | None, module: str, *args: str) -> None:
    env = dict(os.environ, CITYQUERY_RESEARCH="0", CITYQUERY_WEATHER_STAGE=key or "")
    env.pop("DEEPSEEK_API_KEY", None)
    subprocess.run([sys.executable, "-m", module, *args], env=env, check=True)


def main() -> None:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["refresh", "check", "verify", "rollback"])
    action = parser.parse_args().action
    VERSIONS.mkdir(parents=True, exist_ok=True)
    state = json.loads(POINTER.read_bytes()) if POINTER.exists() else {"current": None}
    current = state["current"]
    if action == "check":
        info = available()
        print(json.dumps(dict(**info, current=current, update=info["key"] != current)))
        return
    if action == "refresh":
        stage = VERSIONS / "stage.json"
        if not stage.exists():
            save(stage, available(cache=True))
        info = json.loads(stage.read_bytes())
        key = info["key"]
        root = edition_path(key)
        if key is None or not root.is_dir():
            raise ValueError("Missing staged weather data")
        if not (root / "status.json").exists():
            if key in (current, state.get("previous")):
                raise ValueError("Missing accepted weather status")
            save(root / "source.json", info)
            reuse_metadata(current, info)
            run(key, "scripts.weather")
            run(key, "scripts.weather_extra", "--acquire")
            run(key, "scripts.weather_verify", "--fetch-unit-audit")
            run(key, "scripts.weather_extra_verify")
            run(key, "scripts.weather_audit", "publish")
        else:
            run(key, "scripts.weather_audit", "verify")
        if current != key:
            save(POINTER, {"current": key, "previous": current})
        stage.unlink()
    elif action == "rollback":
        if "previous" not in state:
            raise ValueError("No previous weather edition")
        key = state["previous"]
        run(key, "scripts.weather_audit", "verify")
        save(POINTER, {"current": key, "previous": current})
    else:
        run(current, "scripts.weather_audit", "verify")


if __name__ == "__main__":
    main()
