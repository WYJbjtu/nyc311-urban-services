"""Project official history or an on-demand snapshot into the existing T evidence cards."""

from collections import Counter
from datetime import date, datetime
from pathlib import Path
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

from backend.app.ai.semantic import InvalidAction
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow
from backend.app.services import transit_geo

NY = ZoneInfo("America/New_York")
METRICS = {
    "cjtp": "cjtp_pct",
    "otp": "otp_pct",
    "wait": "wait_min",
    "travel": "travel_min",
    "journey": "journey_min",
    "incidents": "incidents",
    "major": "major",
}


def _link(station: str | None) -> str:
    if not station:
        return ""
    return "#/quick-analysis?" + urlencode({"metric": "transit", "station": station})


def _station(root: Path, name: str) -> dict:
    stop = transit_geo.resolve(root, name)
    if stop["mode"] == "place":
        raise transit_geo.UnresolvedPlace("Select a specific passenger stop, not a landmark.")
    return stop


def _scope(q: Transit, root: Path, day: str) -> tuple[dict, str]:
    if not q.kind:
        raise InvalidAction(
            "Choose history kind daily, monthly, yoy, station, bus, profile or reliability."
        )
    mode = q.mode or next(iter(q.modes), "bus" if q.kind == "bus" else "subway")
    if len(q.modes) > 1 or (q.mode and q.modes and q.modes != [q.mode]):
        raise InvalidAction("Choose one mode per historical analysis.")
    options = {"kind": q.kind, "mode": mode}
    if q.date:
        raise InvalidAction("Use start and end, not a timetable date, for history.")
    if q.start or q.end:
        if q.months:
            raise InvalidAction("Use explicit dates or trailing months, not both.")
        options.update({k: v for k, v in {"start": q.start, "end": q.end}.items() if v})
    if q.kind == "reliability":
        options["metric"] = q.metric
        if q.metric in {"cjtp", "wait", "travel", "journey"}:
            options["period"] = q.period
    if q.route:
        options["route"] = q.route
    if q.day:
        if q.day not in {"weekday", "weekend"}:
            raise InvalidAction(
                "Historical day groups are weekday or weekend, not individual weekdays."
            )
        options["day"] = q.day
    if q.hour is not None:
        options["hour"] = q.hour
    if q.borough:
        options["borough"] = q.borough
    label = q.route or q.borough or ""
    if q.station or q.origin:
        if q.kind not in {"station", "profile"} or mode not in {"subway", "sir"}:
            raise InvalidAction("Station demand is subway/SIR only. Reliability is route-wide.")
        if q.station and q.origin:
            raise InvalidAction("Choose one station OR a radius around origin.")
        if q.station:
            stop = _station(root, q.station)
            if stop["mode"] != mode:
                raise InvalidAction("Select the station's actual transit mode.")
            options["station"] = stop["id"]
            label = stop["name"]
        else:
            place = transit_geo.resolve(root, q.origin)
            nearby = transit_geo.nearby(root, place["id"], day, mode, q.radius)["places"]
            if not nearby:
                raise InvalidAction("No matching stops found in that straight-line radius.")
            options["station"] = ",".join(p["id"] for p in nearby)
            label = place["name"]
    return options, label


def history(q: Transit, eid: str, root: Path, day: str) -> TransitResult:
    from backend.app.services import transit_history

    options, label = _scope(q, root, day)
    # Get the reporting horizon from this particular source, never from GTFS or 311.
    if q.months:
        latest = transit_history.analyze(**options, limit=1)["last"]
        if latest:
            anchor = date.fromisoformat(latest)
            year, month = divmod(anchor.year * 12 + anchor.month - q.months, 12)
            options["start"] = date(year, month + 1, 1).isoformat()
    data = transit_history.analyze(**options, limit=48)
    first = max(filter(None, [data["first"], options.get("start")]), default="")
    last = min(filter(None, [data["last"], options.get("end")]), default="")
    metric = METRICS[q.metric] if q.kind == "reliability" else "rides"
    result = TransitResult(
        id=eid,
        query=q,
        date=f"{first} – {last}" if first and last and first <= last else "",
        edition=f"MTA · {data['citation']} · {data['edition']}",
        note=" ".join(data["notes"]),
        destination=label,
        checked=data["total"],
    )
    if summary := data.get("summary"):
        dates = [row["date"] for row in data["rows"]]
        result.date = f"{min(dates)[:7]} – {max(dates)[:7]}"
        result.rows.append(
            TransitRow(
                label=result.date,
                mode=data["mode"],
                metrics={
                    "rides": summary["value"],
                    "prior": summary["prior"],
                    "months": summary["months"],
                    "change_pct": summary["change_pct"],
                },
            )
        )
    for row in data["rows"]:
        metrics = {metric: row["value"]}
        for key in ("transfers", "average", "days", "hour", "prior", "change_pct", "population"):
            if row.get(key) is not None:
                metrics[key] = row[key]
        station = row.get("station")
        result.rows.append(
            TransitRow(
                label=row.get("name")
                or row.get("date")
                or row.get("route")
                or label
                or data["mode"],
                stop_id=station,
                mode=data["mode"],
                routes=[row["route"]] if row.get("route") else [],
                borough=row.get("borough"),
                district=row.get("district"),
                day=row.get("day"),
                period=row.get("period"),
                category=row.get("category") or row.get("service"),
                link=_link(station),
                metrics=metrics,
            )
        )
    if result.checked > len(result.rows):
        result.note += " Showing the first rows only, not summary totals."
    if q.origin:
        result.note += f" Within {q.radius} m straight-line distance, not walking distance."
    return result


def ny_time(stamp: str) -> str:
    return datetime.fromisoformat(stamp).astimezone(NY).isoformat(timespec="seconds")


def live(q: Transit, eid: str, root: Path) -> TransitResult:
    from backend.app.services import transit_live

    if q.date or q.start or q.end or q.day or q.months:
        raise InvalidAction(
            "Only current service is available. Do not request a past live snapshot."
        )
    name = q.station or q.origin
    stop = _station(root, name) if name else None
    if not stop and not q.route:
        raise InvalidAction("For live service choose a public station or route.")
    station = stop["id"] if stop else None
    data = transit_live.live(station=station, route=q.route or None)
    stamps = {
        f["id"]: ny_time(f["feed_time"])
        for f in data["feeds"]
        if f["state"] == "current" and f["feed_time"]
    }
    states = ", ".join(f"{f['kind']}: {f['state']}" for f in data["feeds"])
    label = stop["name"] if stop else q.route
    result = TransitResult(
        id=eid,
        query=q,
        date=ny_time(data["checked_at"]),
        edition="MTA · GTFS-RT",
        note=(
            "New York snapshot only. Not guaranteed accurate, complete or timely. "
            "Line alerts need not affect this stop. Equipment publication time unverified. "
            + (states or "Unsupported service.")
        ),
        destination=label,
    )
    common = dict(
        label=label, stop_id=station, link=_link(station), mode=stop["mode"] if stop else q.mode
    )
    # Never project provider prose, IDs, URLs, track descriptions or arbitrary fields.
    for trip in data["arrivals"]:
        if trip["feed"] not in stamps or not (trip["arrival"] or trip["departure"]):
            continue
        result.rows.append(
            TransitRow(
                **common,
                routes=[trip["route"]],
                category="prediction",
                feed_time=stamps[trip["feed"]],
                arrival=ny_time(trip["arrival"]) if trip["arrival"] else None,
                departure=ny_time(trip["departure"]) if trip["departure"] else None,
                direction=trip["direction"]
                if trip.get("direction") in {"N", "S", "E", "W"}
                else None,
            )
        )
        if len(result.rows) == 10:
            break
    for feed in data["feeds"]:
        if feed["id"] not in stamps:
            continue
        if feed["kind"] == "alerts":
            alerts = [a for a in data["alerts"] if a["feed"] == feed["id"]]
            routes = sorted({route for a in alerts for route in a["routes"]})
            effects = sorted(
                {
                    a["effect"]
                    for a in alerts
                    if a.get("effect")
                    in {
                        "NO_SERVICE",
                        "REDUCED_SERVICE",
                        "SIGNIFICANT_DELAYS",
                        "DETOUR",
                        "ADDITIONAL_SERVICE",
                        "MODIFIED_SERVICE",
                        "STOP_MOVED",
                        "ACCESSIBILITY_ISSUE",
                    }
                }
            )
            result.rows.append(
                TransitRow(
                    **common,
                    category="alerts",
                    effects=effects,
                    routes=routes,
                    feed_time=stamps[feed["id"]],
                    metrics={"alerts": len(alerts)},
                )
            )
        if feed["kind"] == "trips":
            counts = Counter(c["route"] for c in data["cancellations"] if c["feed"] == feed["id"])
            for route, count in counts.items():
                result.rows.append(
                    TransitRow(
                        **common,
                        category="cancellations",
                        routes=[route],
                        feed_time=stamps[feed["id"]],
                        metrics={"cancellations": count},
                    )
                )
    if data["outages"]:
        result.rows.append(
            TransitRow(**common, category="outages", metrics={"outages": len(data["outages"])})
        )
    return result
