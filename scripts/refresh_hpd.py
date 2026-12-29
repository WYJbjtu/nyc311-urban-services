"""Refresh HPD snapshots in the local research tree. Never connect to PostgreSQL."""

import argparse
import json
import os
import re
import shutil
import sqlite3
from contextlib import closing
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx

from scripts import hpd_build
from scripts.hpd import (
    FIELDS,
    LEGACY_END,
    ROOT,
    B,
    V,
    acquire,
    cohort,
    get,
    now,
    save,
    schema,
    sha,
    verify,
)

POINTER = ROOT / "research.json"
LEGACY = "legacy"
NY = ZoneInfo("America/New_York")


def read(path: Path) -> dict:
    return json.loads(path.read_bytes())


def folder(key: str) -> Path:
    if key == LEGACY:
        return ROOT
    target = ROOT / key
    if not re.fullmatch(r"\d{8}T\d{6}Z", key) or target.resolve() != target:
        raise ValueError("Invalid HPD edition")
    return target


def uri(path: Path) -> str:
    return (path / "accepted.sqlite").as_uri() + "?mode=ro&immutable=1"


def pointer() -> dict:
    if POINTER.exists():
        return read(POINTER)
    if not (ROOT / "accepted.json").exists():
        return {}
    return {"active": LEGACY, "sha256": sha(ROOT / "accepted.json")}


def checked(key: str, digest: str) -> dict:
    target = folder(key)
    report = target / "accepted.json"
    if sha(report) != digest:
        raise ValueError("Changed HPD receipt")
    info = read(report)
    if (key != LEGACY and info["edition"] != key) or info["schema"] != 1:
        raise ValueError("Wrong HPD edition")
    manifest = folder(info["edition"]) / "manifest.json"
    if (
        sha(manifest) != info["manifest_sha256"]
        or sha(target / "accepted.sqlite") != info["sqlite_sha256"]
    ):
        raise ValueError("HPD artifact integrity failure")
    return info


def compare_groups(db: sqlite3.Connection, raw: dict) -> dict:
    """Compare independent Socrata aggregates with the reconstructed tables."""
    checks = {}
    for src, sql, keys in [
        (
            V,
            "SELECT substr(novissueddate,1,7),boroid,class,violationstatus,count(*) "
            "FROM violations GROUP BY 1,2,3,4",
            ["month", "boroid", "class", "violationstatus"],
        ),
        (
            B,
            "SELECT boroid,recordstatusid,lifecycle,count(*) FROM buildings GROUP BY 1,2,3",
            ["boroid", "recordstatusid", "lifecycle"],
        ),
    ]:
        source = raw[src]["rows"]
        expected = {
            tuple(row.get(k, "")[:7] if k == "month" else row.get(k, "") for k in keys): int(
                row["n"]
            )
            for row in source
        }
        observed = {
            tuple(str(k) if k is not None else "" for k in group): n
            for *group, n in db.execute(sql)
        }
        if len(expected) != len(source) or not source or expected != observed:
            raise ValueError("HPD independent source counts disagree")
        checks[src] = len(source)
    return checks


def audit(key: str, digest: str) -> dict:
    info = checked(key, digest)
    target = folder(key)
    raw = folder(info["edition"])
    state = read(raw / "manifest.json")
    end = LEGACY_END if key == LEGACY else info["end_exclusive"]
    if info["where"] != cohort(end):
        raise ValueError("Wrong HPD cohort")
    for src in (V, B):
        entry = state[src]
        if (
            entry["dictionary_sha256"] != hpd_build.REVIEWED[src]
            or "after" not in entry
            or "revision_conflict" in entry
        ):
            raise ValueError("Unreviewed or incomplete HPD source")
        verify(raw, src, entry, end)
    with closing(sqlite3.connect(uri(target), uri=True)) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        if hpd_build.audit(db, state) != info["stats"]:
            raise ValueError("Changed HPD statistics")
        if key != LEGACY:
            controls = raw / "controls.json"
            if (
                sha(controls) != info["controls_sha256"]
                or compare_groups(db, read(controls)) != info["groups"]
            ):
                raise ValueError("Changed HPD verification receipt")
    return info


def activate(key: str, digest: str, prior: dict) -> None:
    if pointer() != prior:
        raise ValueError("HPD pointer changed while refreshing")
    new = {"active": key, "sha256": digest, "switched_at": now()}
    if prior:
        new.update(previous=prior["active"], previous_sha256=prior["sha256"])
    save(POINTER, new)


def probe(client: httpx.Client) -> dict:
    until = min(datetime.now(NY).date() + timedelta(days=1), date(2027, 1, 1)).isoformat()
    result = {"end_exclusive": until}
    for src in (V, B):
        meta = get(client, f"/api/views/{src}").json()
        schema(src, meta)
        params = {"$select": "count(*) as n"}
        if src == V:
            params.update(
                {
                    "$select": "count(*) as n,min(novissueddate) as first,"
                    "max(novissueddate) as last",
                    "$where": cohort(until),
                }
            )
        response = get(client, f"/resource/{src}.json", **params)
        (row,) = response.json()
        result[src] = {
            "updated": meta["rowsUpdatedAt"],
            "modified": response.headers["last-modified"],
            "count": int(row["n"]),
            **({"first": row["first"][:10], "last": row["last"][:10]} if src == V else {}),
        }
    return result


def matches(manifest: dict, latest: dict) -> bool:
    return all(
        manifest[src]["rowsUpdatedAt"] == latest[src]["updated"]
        and manifest[src]["before"]["source_modified"] == latest[src]["modified"]
        and manifest[src]["before"]["count"] == latest[src]["count"]
        and "revision_conflict" not in manifest[src]
        for src in (V, B)
    )


def capture_controls(client: httpx.Client, target: Path, state: dict, end: str) -> dict:
    data = {}
    for src, group in [
        (V, "date_trunc_ym(novissueddate),boroid,class,violationstatus"),
        (B, "boroid,recordstatusid,lifecycle"),
    ]:
        params = {
            "$select": group.replace(
                "date_trunc_ym(novissueddate)", "date_trunc_ym(novissueddate) as month"
            )
            + ",count(*) as n",
            "$group": group,
            "$limit": "10000",
        }
        if src == V:
            params["$where"] = cohort(end)
        response = get(client, f"/resource/{src}.json", **params)
        if response.headers["last-modified"] != state[src]["after"]["source_modified"]:
            raise ValueError("HPD revision changed during validation")
        data[src] = {
            "url": str(response.url),
            "observed_at": now(),
            "modified": response.headers["last-modified"],
            "rows": response.json(),
        }
    save(target / "controls.json", data)
    return data


def changes(db: sqlite3.Connection, prior: str, prior_end: str) -> dict:
    db.execute("ATTACH DATABASE ? AS old", (uri(folder(prior)),))
    out = {}
    for src, table in [(V, "violations"), (B, "buildings")]:
        key, *fields = FIELDS[src]
        predicates = [f"sum(n.{k} IS NOT o.{k}) AS {k}" for k in fields]
        any_field = " OR ".join(f"n.{k} IS NOT o.{k}" for k in fields)
        sql = (
            f"SELECT count(*) AS retained, sum({any_field}) AS changed, "
            + ",".join(predicates)
            + f" FROM old.{table} o JOIN main.{table} n USING({key})"
        )
        both = dict(db.execute(sql).fetchone())
        for prefix, label in [("main", "new"), ("old", "absent")]:
            both[label] = (
                db.execute(f"SELECT count(*) FROM {prefix}.{table}").fetchone()[0]
                - both["retained"]
            )
        if src == V:
            both["new_in_old_scope"] = db.execute(
                "SELECT count(*) FROM main.violations n LEFT JOIN old.violations o "
                "USING(violationid) WHERE o.violationid IS NULL AND n.novissueddate<?",
                (prior_end,),
            ).fetchone()[0]
        out[table] = both
    return out


def refresh(client: httpx.Client, prior: dict, latest: dict, previous: dict) -> dict:
    end = latest["end_exclusive"]
    target = folder(datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ"))
    ROOT.mkdir(parents=True, exist_ok=True)
    for file in sorted(ROOT.glob("*/manifest.json"), reverse=True):
        if file.resolve() != file or file.parent.name == previous.get("edition"):
            continue
        state = read(file)
        if not matches(state, latest):
            continue
        # A local midnight alone must not discard resumable pages. Reuse the
        # narrower observation scope only if it already contains the source max.
        original_end = state[V]["where"].split("'")[-2][:10]
        if not latest[V]["last"] < original_end <= end or state[V]["where"] != cohort(original_end):
            continue
        end = original_end
        # An already sealed edition (e.g. after rollback) is reusable, not a staging area.
        report = file.parent / "accepted.json"
        if report.exists() and "groups" in read(report):
            digest = sha(report)
            info = audit(file.parent.name, digest)
            activate(file.parent.name, digest, prior)
            return info
        target = file.parent
        break
    if shutil.disk_usage(ROOT).free < 2_000_000_000:
        raise ValueError("Insufficient free space to stage HPD")
    acquire(target, end)
    manifest = read(target / "manifest.json")
    if not matches(manifest, latest):
        raise ValueError("HPD revision changed since preflight")
    controls = capture_controls(client, target, manifest, end)
    info = hpd_build.build(target, end=end, versioned=True)
    with closing(sqlite3.connect(uri(target), uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA temp_store=MEMORY")
        first, last = db.execute(
            "SELECT min(novissueddate),max(novissueddate) FROM violations"
        ).fetchone()
        if (first, last) != (latest[V]["first"], latest[V]["last"]):
            raise ValueError("HPD date extrema disagree")
        info.update(
            {
                "first": first,
                "last": last,
                "end_exclusive": end,
                "complete_through": (
                    date.fromisoformat(last).replace(day=1) - timedelta(days=1)
                ).isoformat(),
                "previous_edition": previous.get("edition"),
                "changes": changes(db, prior["active"], previous.get("end_exclusive", LEGACY_END))
                if prior
                else None,
                "groups": compare_groups(db, controls),
                "controls_sha256": sha(target / "controls.json"),
                "publication": {
                    src: datetime.fromtimestamp(latest[src]["updated"], UTC).isoformat()
                    for src in (V, B)
                },
                "refreshed_at": now(),
            }
        )
    # Pin both source revisions across acquisition, validation and comparison.
    if not matches(manifest, probe(client)):
        raise ValueError("HPD source changed before activation")
    save(target / "accepted.json", info)
    digest = sha(target / "accepted.json")
    checked(target.name, digest)
    activate(target.name, digest, prior)
    return info


def run(action: str) -> dict:
    prior = pointer()
    if action == "rollback":
        if "previous" not in prior:
            raise ValueError("No earlier HPD edition")
        info = audit(prior["previous"], prior["previous_sha256"])
        activate(prior["previous"], prior["previous_sha256"], prior)
    elif action == "verify":
        if not prior:
            raise ValueError("No accepted HPD edition")
        info = audit(prior["active"], prior["sha256"])
    elif action in ("check", "refresh"):
        info = checked(prior["active"], prior["sha256"]) if prior else {}
        with httpx.Client(timeout=httpx.Timeout(110, connect=12), follow_redirects=True) as client:
            latest = probe(client)
            update = info.get("last") != latest[V]["last"] or not matches(
                read(folder(info["edition"]) / "manifest.json"), latest
            )
            if action == "check":
                return {
                    "id": "hpd",
                    "edition": info.get("edition"),
                    "update": update,
                    "source": latest,
                }
            if update:
                info = refresh(client, prior, latest, info)
            else:
                return {"id": "hpd", "edition": info["edition"], "status": "unchanged"}
    else:
        raise ValueError("Unknown HPD operation")
    return {
        "id": "hpd",
        "edition": info["edition"],
        "count": info["stats"]["violations"],
        "inventory": info["stats"]["buildings"],
        "last": info.get("last"),
        "status": action,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("check", "verify", "refresh", "rollback"))
    os.umask(0o077)
    print(json.dumps(run(parser.parse_args().action)))


if __name__ == "__main__":
    main()
