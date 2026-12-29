"""Reuse the timetable scan. A selection here is public and independent of market data."""

from pathlib import Path
from typing import TYPE_CHECKING

from backend.app.ai.semantic import InvalidAction
from backend.app.schemas.transit import CommuteRequest
from backend.app.services import transit, transit_geo

if TYPE_CHECKING:
    from backend.app.ai.transit_tools import Transit, TransitResult


def identity(p: dict) -> tuple[str, str]:
    # A shared boarding point does not turn two residential areas into one market.
    return p["id"], p.get("area", "")


def matches(p: dict, name: str) -> bool:
    return name.strip().casefold() in {
        s.casefold()
        for s in [p["id"], p["name"], p.get("area", ""), f"{p.get('area', '')} · {p['name']}"]
        if s
    }


def revise_origins(base: dict, change: "Transit") -> dict[str, list[str]]:
    """Edit a named cohort without accidentally switching to citywide discovery."""

    def keyed(names: list[str]) -> dict[str, str]:
        return {name.strip().casefold(): name for name in names}

    add = keyed(change.add_origins)
    remove = keyed(change.remove_origins)
    if add.keys() & remove.keys():
        raise InvalidAction("Cannot add and remove the same origin in one revision.")
    origin = change.origin or base["origin"]
    explicit = keyed(change.origins or base["origins"] or ([origin] if origin else []))
    additions = keyed(base["add_origins"])
    exclusions = keyed(base["remove_origins"])
    for key, name in add.items():
        exclusions.pop(key, None)
        if key not in explicit:
            additions[key] = name
    for key, name in remove.items():
        # Retracting an addition outside a fixed cohort is not an exclusion from
        # that original cohort. For discovery, resolve before subtracting because
        # the name may also designate one of the built-in public anchors.
        if explicit and key in additions and key not in explicit:
            additions.pop(key)
        else:
            exclusions[key] = name
    return {"add_origins": list(additions.values()), "remove_origins": list(exclusions.values())}


def selection(root: Path, q: "Transit") -> list[dict]:
    pool = transit_geo.anchors(root)

    def resolve(name: str) -> dict:
        choices = [
            p
            for p in pool
            if p["area"].casefold() == name.strip().casefold()
            or f"{p['area']} · {p['name']}".casefold() == name.strip().casefold()
        ]
        if len(choices) == 1:
            return choices[0]
        return transit_geo.resolve(root, name)

    def allowed(p: dict) -> bool:
        return (not q.borough or p.get("borough") == q.borough) and (
            not q.districts or p.get("district") in q.districts
        )

    explicit = q.origins or ([q.origin] if q.origin else [])
    items = [p for p in pool if allowed(p)] if not explicit else []
    for name in [*explicit, *q.add_origins]:
        p = resolve(name)
        if not allowed(p):
            raise InvalidAction(
                "Origin outside the selected geography. Clarify; never silently expand the area."
            )
        if not any(i["id"] == p["id"] for i in items) or p.get("area"):
            items.append(p)
    for name in q.remove_origins:
        found = [p for p in items if matches(p, name)]
        if not found:
            point = resolve(name)
            found = [p for p in items if p["id"] == point["id"]]
        if not found:
            raise InvalidAction(
                "Excluded origin not in the comparison. Use the exact area or anchor name."
            )
        if len(found) > 1 and not all(p["id"] == found[0]["id"] for p in found):
            raise InvalidAction("Ambiguous origin. Specify the exact area or stop ID.")
        items = [p for p in items if p not in found]
    return list({identity(p): p for p in items}.values())


def discover(root: Path, q: "Transit", options: dict) -> dict:
    explicit = q.origins or ([q.origin] if q.origin else [])
    request = CommuteRequest(
        **options,
        origins=explicit,
        destination=q.destination,
        borough=q.borough or "",
        limit_min=q.limit_min,
    )
    points = selection(root, q)
    # With an explicit addition keep its outcome even if there is no path.
    if q.add_origins and not explicit:
        request = request.model_copy(update={"origins": q.add_origins})
    plan = transit.plan(request, selection=points)
    if not explicit:
        plan["rows"].sort(key=_schedule_order)
    return plan


def _schedule_order(row: dict) -> tuple:
    return (
        not row["within"],
        row["median"] is None,
        row["median"],
        row["max"] is None,
        row["max"],
        row["area"],
    )


def relimit(plan: dict, q: "Transit") -> dict:
    """The router never prunes by limit_min. Re-test immutable complete samples."""
    if plan["limit_min"] == q.limit_min:
        return plan
    rows = []
    for row in plan["rows"]:
        # Engine seconds -> two decimal minutes is injective at one-second
        # resolution. Reconstruct each duration, not a median or displayed mean.
        samples = row["samples"]
        fits = len(samples) == 3 and all(
            m is not None and round(m * 60) <= q.limit_min * 60 for m in samples
        )
        rows.append({**row, "within": fits})
    if not q.origins and not q.origin:
        rows.sort(key=_schedule_order)
    return {**plan, "limit_min": q.limit_min, "rows": rows}


def visible(plan: dict, q: "Transit") -> dict:
    """Only truncate nonmatches, never the set screened for the user's limits."""
    rows = plan["rows"]
    if q.origins or q.origin or q.add_origins or (q.criteria and q.criteria.soft_commute):
        return plan
    fits = [r for r in rows if r["within"]]
    return {**plan, "rows": fits or rows[:3]}


def schedule_key(q: "Transit") -> dict:
    # Keep service date, time, transfer/walk limits, access and identity. The
    # accepted timetable edition and resolved service day are checked at read.
    key = q.model_dump(exclude={"criteria", "reliability", "previous", "limit_min"})
    key["modes"] = sorted(q.modes)
    key["districts"] = sorted(q.districts)
    return key


def project_public_metrics(result: "TransitResult") -> None:
    """Only bind noncommercial district observations to the corresponding T rows."""
    screen = result.comparison
    if screen is None:
        return
    for target, row in zip(result.rows, screen.rows, strict=True):
        if target.stop_id != row.origin.id or target.district != row.origin.district:
            raise InvalidAction("Candidate identity mismatch. Do not combine results.")
        for key, value in [
            ("heat_per_100", row.heat),
            ("maintenance_per_100", row.maintenance),
            ("heat_requests", row.heat_requests),
            ("residential_noise", row.noise),
            ("district_requests", row.requests),
        ]:
            if value is not None:
                target.metrics[key] = value
        if row.noise is not None and row.requests:
            target.metrics["noise_share_pct"] = 100 * row.noise / row.requests
