"""Explicit local rental maintenance. Only metadata checks contact a provider by default.

A new commercial payload requires same-day access/usage review (see phase2e-market.md).
Caller holds the research maintenance lock. Both HUD products have pinned release criteria.
"""

import argparse
import json
import os
import re
from datetime import UTC, datetime
from email.parser import BytesHeaderParser
from email.utils import parsedate_to_datetime
from pathlib import Path

import httpx

from scripts import market_verify, metro_fmr, safmr
from scripts import rental_market as market
from scripts.rental_market import require

FILES = (*market.STREET_FILES.values(), *market.ZORI_FILES.values())


def read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def batch(pointer: dict) -> str:
    edition = pointer["path"].split("/")[0]
    require(bool(re.fullmatch(r"\d{8}T\d{6}Z", edition)), "Invalid edition")
    return edition


def verify_market(pointer: dict) -> dict:
    edition = batch(pointer)
    folder = market.ROOT / edition
    for key in ("market.json", "manifest.json"):
        require((folder / key).is_file(), "Missing monthly artifact")
    require(
        market.build(edition, market.ROOT, activate=False) == pointer, "Invalid monthly receipt"
    )
    return market_verify.crosscheck(folder)


def verify() -> dict:
    pointer = read(market.ROOT / "accepted.json")
    result = {"market": batch(pointer), **verify_market(pointer)}
    for name, module in (("safmr", safmr), ("metro_fmr", metro_fmr)):
        pointer = read(module.ROOT / "accepted.json")
        require(module.verify(module.ROOT / batch(pointer)) == pointer, "Invalid HUD receipt")
        result[name] = batch(pointer)
    return result


def fingerprint(headers: httpx.Headers, length: int) -> dict:
    modified = parsedate_to_datetime(headers["last-modified"]).astimezone(UTC)
    require(modified <= datetime.now(UTC) and length > 0, "Invalid metadata clock/length")
    return {"etag": headers.get("etag"), "modified": modified.isoformat(), "bytes": length}


def local_files(folder: Path) -> dict:
    result = {}
    for _, filename, receipt in FILES:
        raw = (folder / f"{receipt}.headers").read_bytes()
        meta = BytesHeaderParser().parsebytes(raw.split(b"\n", 1)[1])
        result[filename] = fingerprint(
            httpx.Headers({k: meta[k] for k in ("etag", "last-modified") if meta[k]}),
            (folder / filename).stat().st_size,
        )
    return result


def remote_files(client: httpx.Client) -> dict:
    result = {}
    for url, name, _ in FILES:
        response = client.head(url)
        require(
            response.status_code == 200
            and "x-amzn-waf-action" not in response.headers
            and "cf-mitigated" not in response.headers,
            f"Metadata refused: HTTP {response.status_code}",
        )
        require(bool(response.headers.get("etag")), "No release validator; review provider")
        result[name] = fingerprint(response.headers, int(response.headers["content-length"]))
    return result


def check_hud(client: httpx.Client) -> dict:
    # HUD USER's challenge is not an API. Do not repeatedly hit it or try to solve it.
    results = {}
    for label, sources in [("safmr", safmr.sources()), ("metro_fmr", metro_fmr.urls())]:
        try:
            item, table = (
                client.get(sources[k]).raise_for_status().json()
                for k in ("item.json", "table.json")
            )
            if label == "safmr":
                safmr.check_vintage(item, table, table)
            else:
                metro_fmr.vintage(item, table)
            results[label] = "FY2026 unchanged"
        except (KeyError, IndexError, ValueError, TypeError, httpx.HTTPError):
            results[label] = "unavailable or changed; retained accepted data pending notice review"
    return results


def stage(client: httpx.Client, pins: dict, active: str, local: dict) -> str:
    root = market.ROOT
    marker = root / "pending.json"
    checkpoint = read(marker) if marker.exists() else {}
    if checkpoint.get("pins") != pins or checkpoint.get("edition") == active:
        edition = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
        (root / edition).mkdir(mode=0o700)
        checkpoint = {"pins": pins, "edition": edition, "files": {}}
        safmr.write(root / edition / "release.json", pins)
        safmr.write(marker, checkpoint)
    edition = checkpoint["edition"]
    require(bool(re.fullmatch(r"\d{8}T\d{6}Z", edition)), "Invalid staged edition")
    folder = root / edition
    require(
        folder.is_dir()
        and not folder.is_symlink()
        and not (root / "history" / f"{edition}.json").exists()
        and read(folder / "release.json") == pins,
        "Invalid staging directory",
    )
    for url, name, token in FILES:
        proof = folder / f"{token}.headers"
        dest = folder / name
        if name in checkpoint["files"]:
            require(
                checkpoint["files"][name] == [safmr.sha(dest), safmr.sha(proof)],
                "Staged file checksum failed",
            )
            continue
        if pins[name] == local[name]:
            # Byte copies (not hard links); retain the original acquisition clock.
            raw = (root / active / name).read_bytes()
            headers = (root / active / proof.name).read_bytes()
        else:
            with client.stream("GET", url) as response:
                raw, headers = market.read_download(response, name.endswith(".zip"))
                require(
                    fingerprint(response.headers, len(raw)) == pins[name],
                    "Released file changed during capture",
                )
        # Writes are confined to a new directory. Never touch an accepted edition.
        for path, data in ((dest, raw), (proof, headers)):
            temp = path.with_suffix(".part")
            temp.write_bytes(data)
            temp.replace(path)
        checkpoint["files"][name] = [market.sha(raw), market.sha(headers)]
        safmr.write(marker, checkpoint)
    return edition


def switch(previous: dict, candidate: dict) -> None:
    verify_market(candidate)
    current = market.ROOT / "accepted.json"
    require(read(current) == previous, "Accepted edition moved")
    if previous != candidate:
        history = market.ROOT / "history"
        history.mkdir(mode=0o700, exist_ok=True)
        market.persist(history / f"{batch(previous)}.json", market.encode(previous))
        safmr.write(market.ROOT / "previous.json", previous)
        safmr.write(current, candidate)


def changes(before: str, after: str) -> dict:
    def cells(edition: str) -> dict:
        rows = json.loads((market.ROOT / edition / "market.json").read_bytes())
        return {
            (r["region_id"], r["metric"], r["bedrooms"], month): v
            for r in rows
            for month, v in r["values"].items()
        }

    old, new = cells(before), cells(after)
    # A series or historical period disappearing needs review, never silent deletion.
    require(old.keys() <= new.keys(), "Monthly coverage regressed; review candidate")
    return {
        "new_cells": len(new) - len(old),
        "revised_cells": sum(v != new[k] for k, v in old.items()),
    }


def run(operation: str) -> dict:
    if operation == "verify":
        return verify()
    current = read(market.ROOT / "accepted.json")
    active = batch(current)
    if operation == "rollback":
        backup = market.ROOT / "previous.json"
        if backup.exists():
            switch(current, read(backup))
            return {"action": "market rollback", **verify()}
        return {"action": "no previous successor; retained accepted editions", **verify()}
    require(operation in ("check", "refresh"), "Unknown command")
    with httpx.Client(
        timeout=30, trust_env=False, follow_redirects=False, headers={"Accept-Encoding": "identity"}
    ) as client:
        hud = check_hud(client)
        if operation == "refresh" and hud["metro_fmr"] == "FY2026 unchanged":
            metro_fmr.acquire(client)
        pins = remote_files(client)
        local = local_files(market.ROOT / active)
        changed = [name for name, meta in pins.items() if local[name] != meta]
        report = {
            "checked": datetime.now(UTC).isoformat(),
            "hud": hud,
            "monthly_files": pins,
            "changed": changed,
        }
        if operation == "check":
            return report
        previous = verify()
        if changed:
            require(
                os.getenv("CITYQUERY_MARKET_TERMS_REVIEWED")
                == datetime.now(UTC).date().isoformat(),
                "Review source terms before downloading new release; accepted pointer unchanged.",
            )
            edition = stage(client, pins, active, local)
            require(
                local_files(market.ROOT / edition) == pins == remote_files(client),
                "Provider release changed before validation",
            )
            candidate = market.build(edition, market.ROOT, activate=False)
            report.update(changes(active, edition))
            switch(current, candidate)
            (market.ROOT / "pending.json").unlink(missing_ok=True)
        report["verified"] = verify() if changed else previous
        report["completed_at"] = datetime.now(UTC).isoformat()
        folder = market.ROOT / "checks"
        folder.mkdir(mode=0o700, exist_ok=True)
        safmr.write(folder / (datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ") + ".json"), report)
        return report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("operation", choices=("check", "refresh", "verify", "rollback"))
    report = run(parser.parse_args().operation)
    report.pop("monthly_files", None)  # release validators stay in the local maintenance receipt
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    os.umask(0o077)
    main()
