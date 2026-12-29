"""Read the accepted HPD edition. Only fixed SQL expressions, never model-supplied SQL."""

import hashlib
import json
import re
import sqlite3
from collections import defaultdict
from contextlib import closing
from functools import lru_cache
from pathlib import Path
from time import monotonic

from backend.app.ai.housing import Housing, HousingResult, HousingRow, rate
from backend.app.ai.housing_catalog import (
    CLASSES,
    DIRECTORY,
    END,
    LAST,
    ORDERS,
    RECEIPT_SHA,
    START,
)
from backend.app.ai.semantic import MAX_ROWS, InvalidAction, Unverified
from backend.app.db.reader import QueryTimeout
from backend.app.schemas.geography import BOROUGHS, DISTRICTS

STORE = DIRECTORY / "accepted.sqlite"
BREAKDOWN = {
    "month": "substr(v.novissueddate,1,7)",
    "category": "c.category",
    "class": "v.class",
    "status": "v.violationstatus",
    "detail": "v.currentstatus",
    "order": "v.ordernumber",
    "notice": "v.novtype",
    None: "''",
}


@lru_cache(maxsize=2)
def digest(path: Path, inode: int, change_ns: int, size: int) -> str:
    # Rehash on any write or atomic replacement; do not charge 180 MB per projection.
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def edition() -> dict:
    if not STORE.is_file() or not STORE.with_suffix(".json").is_file():
        raise InvalidAction(
            "HPD edition unavailable; use other sources for context, not as violations."
        )
    receipt = STORE.with_suffix(".json").read_bytes()
    if RECEIPT_SHA and hashlib.sha256(receipt).hexdigest() != RECEIPT_SHA:
        raise Unverified
    state = json.loads(receipt)
    s = STORE.stat()
    if (
        state.get("schema") != 1
        or not re.fullmatch(r"\d{8}T\d{6}Z", state.get("edition", ""))
        or state.get("sqlite_sha256") != digest(STORE, s.st_ino, s.st_ctime_ns, s.st_size)
    ):
        raise Unverified
    raw = STORE.parent if STORE.parent.name == state["edition"] else STORE.parent / state["edition"]
    manifest = (raw / "manifest.json").read_bytes()
    if hashlib.sha256(manifest).hexdigest() != state.get("manifest_sha256"):
        raise Unverified
    source = json.loads(manifest)
    for key, field in [("wvxf-dwi5", "observed_at"), ("kj4p-ruqc", "inventory_observed_at")]:
        if source[key]["pages"][-1]["observed_at"] != state.get(field):
            raise Unverified
    return state


def research_status() -> dict:
    info = edition()
    publication = info.get("publication", {})
    return {
        "id": "hpd",
        "edition": info["edition"],
        "first": info.get("first", "2025-01-02"),
        "scoped_from": START,
        "last": LAST,
        "complete_through": END,
        "partial": [LAST[:7]] if END < LAST else [],
        "published": publication.get("wvxf-dwi5"),
        "acquired": info["observed_at"],
        "refreshed_at": info.get("refreshed_at", info["observed_at"]),
        "count": info["stats"]["violations"],
        "buildings": info["stats"]["buildings"],
        "inventory_published": publication.get("kj4p-ruqc"),
        "inventory_acquired": info["inventory_observed_at"],
        "metrics": ["violations", "buildings", "class", "status", "per_100_buildings"],
        "geographies": ["NYC", "borough", "HPD inventory district"],
        "missing": [],
        "notes": [
            "NOV issuance date including reissues; recent incomplete month is provisional.",
            "Open/Close and inventory as observed, not historical. Aggregate disclosure only.",
            "Source publication clock is Socrata rowsUpdatedAt, not an issuance date.",
        ],
    }


def months(start: str, end: str) -> list[str]:
    def index(day: str) -> int:
        return int(day[:4]) * 12 + int(day[5:7]) - 1

    return [f"{i // 12:04}-{i % 12 + 1:02}" for i in range(index(start), index(end) + 1)]


def select(db: sqlite3.Connection, result: HousingResult) -> dict[str, dict[str, tuple]]:
    q = result.query
    conditions = ["v.novissueddate BETWEEN ? AND ?"]
    params = [q.start, q.end_inclusive]

    def include(field: str, values: list) -> None:
        if values:
            conditions.append(field + " IN (" + ",".join("?" for _ in values) + ")")
            params.extend(values)

    include("v.class", q.classes)
    include("v.violationstatus", [q.status] if q.status else [])
    include("v.novtype", [q.notice] if q.notice else [])
    codes = {
        code: (category, short)
        for code, category, short in db.execute("SELECT ordernumber,category,short FROM codes")
    }
    orders = q.orders or sorted({v for k in q.conditions for v in ORDERS[k]})
    if not set(orders) <= codes.keys() or not set(q.categories) <= {v[0] for v in codes.values()}:
        raise InvalidAction(
            "Unknown HPD order or category. Use group_by:[category] or a documented condition."
        )
    include("v.ordernumber", orders)
    include("c.category", q.categories)
    if q.conditions:
        result.notes.append(
            "Union of selected dictionary orders (no double counting): "
            + "; ".join(f"{k}: {', '.join(ORDERS[k])}" for k in q.conditions)
            + ". Official categories: "
            + ", ".join(sorted({codes[k][0] for k in orders}))
        )
    if q.orders:
        result.notes.extend(codes[o][1] + " · " + codes[o][0] for o in orders)
    if q.area == "district" or q.districts:
        area = "v.district"
        include(area, [int(d) for d in q.areas])
    elif q.area == "borough" or q.boroughs:
        area = "v.boroid"
        include(area, [BOROUGHS.index(b) + 1 for b in q.areas])
    else:
        area = "'NYC'"
    join = (
        "LEFT JOIN codes c ON c.ordernumber=v.ordernumber"
        if q.categories or q.split == "category"
        else ""
    )
    # Membership is materialized once with an audited many-to-one BuildingID join.
    sql = f"""SELECT {area}, coalesce({BREAKDOWN[q.split]},'Unmapped'),
              count(*),count(distinct v.buildingid),sum(v.covered),
              count(distinct v.buildingid) FILTER(WHERE v.covered)
            FROM violations v {join} WHERE {" AND ".join(conditions)} GROUP BY 1,2"""
    groups = defaultdict(dict)
    for key, g, n, buildings, n_active, b_active in db.execute(sql, params):
        label = BOROUGHS[key - 1] if area == "v.boroid" else str(key)
        if q.split == "order":
            if g != "Unmapped" and not re.fullmatch(r"[0-9]{1,4}[A-Z]?", g):
                raise Unverified
            g = codes[g][1] + " · " + codes[g][0] if g in codes else "Unmapped order " + g
        if q.split == "detail" and not re.fullmatch(r"[A-Za-z ,./()-]{1,100}|CIV14 MAILED", g):
            raise Unverified
        if (
            label not in q.areas
            or g in groups[label]
            or not (0 <= b_active <= buildings <= n and b_active <= n_active <= n)
        ):
            raise Unverified
        groups[label][g] = (n, buildings, n_active, b_active)
    return groups


def project(db: sqlite3.Connection, result: HousingResult) -> None:
    q = result.query
    areas = q.areas
    groups = select(db, result)
    by = "district" if q.districts or q.area == "district" else "boroid"
    inventory = {}
    for key, n in db.execute(f"SELECT {by},count(*) FROM buildings WHERE covered=1 GROUP BY 1"):
        if key is not None:
            inventory[str(key) if by == "district" else BOROUGHS[key - 1]] = n
    if by == "boroid":
        inventory["NYC"] = sum(inventory.values())
    grid = {
        None: [""],
        "class": q.classes or list(CLASSES),
        "month": months(q.start, q.end_inclusive),
        "notice": [q.notice] if q.notice else ["Original", "Reissued"],
        "status": [q.status] if q.status else ["Open", "Close"],
    }
    for area in areas:
        code = int(area) if area.isdecimal() else None
        borough = DISTRICTS[code][0] if code else (None if area == "NYC" else area)
        label = f"{borough} CD {code % 100}" if code else area
        data = groups[area]
        total = sum(row[0] for row in data.values())
        if q.split in grid:
            labels = list(dict.fromkeys([*grid[q.split], *data]))
        else:
            labels = sorted(data, key=lambda g: (-data[g][0], g))[: q.top]
            if not labels:
                labels = ["No matching notices"]
        for g in labels:
            n, b, na, ba = data.get(g, (0, 0, 0, 0))
            covered = inventory.get(area)
            if ba and (not covered or ba > covered):
                raise Unverified
            metrics = {
                "violations": n,
                "buildings": b,
                "matched_violations": na,
                "matched_buildings": ba,
                "covered": covered,
                "per_100_buildings": rate(na, covered, 100),
                "affected_pct": rate(ba, covered, 100),
            }
            if q.split:
                metrics.update(base=total, share_pct=rate(n, total, 100))
            result.rows.append(
                HousingRow(
                    label=label + (" · " + g if g else ""),
                    borough=borough,
                    district=code,
                    group=g or None,
                    metrics=metrics,
                )
            )
    if len(result.rows) > MAX_ROWS:
        raise InvalidAction(
            "Too many rows to display. Narrow HPD filters, remove a dimension or use top "
            "for category/order/detail."
        )
    if q.split:
        result.notes.append(
            "share_pct uses all selected violations in that area before top. Distinct buildings "
            "overlap across groups. No matching notices ≠ no hazards."
        )
    if q.split == "class" or q.classes:
        result.notes.append(
            "A non-hazardous; B hazardous; C immediately hazardous; I informational (not ordinal)."
        )


def aggregate(q: Housing, eid: str) -> HousingResult:
    info = edition()
    result = HousingResult(
        id=eid,
        edition_sha256=info["sqlite_sha256"],
        query=q,
        observed_at=info["observed_at"],
        notes=[
            "NOV sent date; includes reissues unless filtered. Status observed on acquisition "
            "only, not historical inventory.",
            "buildings = distinct IDs in cohort. Building rates use matched_violations or "
            "matched_buildings / active HPD Building records × 100. Inventory observed "
            + info["inventory_observed_at"][:10]
            + ", not all NYC stock.",
        ],
    )
    if q.end_inclusive > END:
        result.notes.append(
            f"Issuance after {END} is provisional; latest observed notice date {LAST}. "
            "Do not compare a partial month to a full prior month."
        )
    deadline = monotonic() + 10
    with closing(
        sqlite3.connect(STORE.as_uri() + "?mode=ro&immutable=1", uri=True, timeout=2)
    ) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.set_progress_handler(lambda: int(monotonic() > deadline), 10000)
        try:
            project(db, result)
        except sqlite3.OperationalError as exc:
            if exc.sqlite_errorcode == sqlite3.SQLITE_INTERRUPT:
                raise QueryTimeout from None
            raise
    if edition() != info:
        raise Unverified
    return result
