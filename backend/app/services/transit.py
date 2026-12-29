"""Public journey and commute operations shared by Explore and the analytical tools."""

from contextlib import closing
from datetime import date
from statistics import median
from typing import Any

from backend.app.schemas.geography import BOROUGHS
from backend.app.schemas.transit import CommuteRequest, JourneyRequest
from backend.app.services import transit_dates, transit_geo, transit_store
from backend.app.services.transit_router import CONCURRENT, Network, clock, minutes, network


def _summary(
    net: Network,
    origins: list[dict],
    results: dict,
    request: CommuteRequest,
    *,
    include_misses: bool = False,
) -> list:
    rows = []
    with closing(net.db()) as db:
        for i, origin in enumerate(origins):
            winners = [results[i, s][0] if results[i, s] else None for s in range(3)]
            available = [p for p in winners if p is not None]
            high = max((p.seconds for p in available), default=None)
            within = len(available) == 3 and high is not None and high <= request.limit_min * 60
            if not within and not request.origins and not (include_misses and len(available) == 3):
                continue
            # Routes and transfer counts for each sampled departure are retained;
            # the displayed transfer figure is the maximum, not a synthetic trip.
            lines = []
            # Keep boarding identities for local evidence joins. A route name alone
            # cannot identify the mode, and an NTA anchor need not be the first stop.
            boardings: dict[tuple[str, str, str], str] = {}
            sample_waits: list[float | None] = []
            for winner in winners:
                labels = []
                if winner:
                    ride_seconds = 0
                    for leg in winner.rides:
                        route = db.execute(
                            "SELECT route FROM rides WHERE id=?", (leg.trip,)
                        ).fetchone()[0]
                        labels.append(route)
                        _, mask, _, _, _, _ = map(int, net.trips[leg.trip])
                        mode = net.modes[mask.bit_length() - 1]
                        index = int(net.calls[leg.board, 0])
                        boardings[mode, route, net.ids[index]] = net.names[index]
                        ride_seconds += int(net.calls[leg.alight, 1]) - int(net.calls[leg.board, 2])
                    if not labels:
                        labels.append("Walk")
                    sample_waits.append(minutes(winner.seconds - winner.walk - ride_seconds))
                else:
                    sample_waits.append(None)
                lines.append(labels)
            rows.append(
                {
                    "origin": origin,
                    "area": origin.get("area", origin["name"]),
                    "min": minutes(min(p.seconds for p in available)) if available else None,
                    "median": minutes(int(median(p.seconds for p in available)))
                    if len(available) == 3
                    else None,
                    "max": minutes(high) if high is not None else None,
                    "transfers": max((p.transfers for p in available), default=None),
                    "within": within,
                    "samples": [minutes(p.seconds) if p else None for p in winners],
                    "routes": list(dict.fromkeys(line for options in lines for line in options)),
                    "sample_routes": lines,
                    "boardings": [
                        {"mode": mode, "route": route, "station": station, "name": name}
                        for (mode, route, station), name in boardings.items()
                    ],
                    "sample_walk_min": [minutes(p.walk) if p else None for p in winners],
                    "sample_wait_min": sample_waits,
                    "sample_transfers": [p.transfers if p else None for p in winners],
                }
            )
    if not request.origins:
        rows.sort(key=lambda r: (r["median"], r["max"], r["area"]))
    return rows


def plan(request: JourneyRequest | CommuteRequest, *, selection: list[dict] | None = None) -> dict:
    """An internal verified selection retains missed limits for decision support.

    The public HTTP tool never accepts a list of coordinates. The routing scan,
    winning paths and exact (seconds) limit test are identical in both views.
    """
    root = transit_store.active()
    status = transit_store.status()
    day = date.fromisoformat(request.date or status["default_date"])
    if not 2000 <= day.year <= 2100:
        raise ValueError("Choose a service date within the timetable edition.")
    epoch = transit_dates.departure(day, request.time)
    feeds = {f for f, _ in transit_dates.services(root, day, request.typical)}
    subtitle = (
        "supplemented subway · some planned changes"
        if "supplement" in feeds
        else "regular subway"
        if "subway" in feeds
        else "no subway calendar"
    )
    notes = [f"{day:%a %Y-%m-%d} · New York · scheduled only, not live · {subtitle}."]
    missing = [
        f["feed"]
        for f in status["feeds"]
        if f["feed"] not in feeds and f["feed"] not in {"subway", "supplement"}
    ]
    if missing:
        notes.append("No service calendar today: " + ", ".join(missing) + ".")
    destination = transit_geo.resolve(root, request.destination)
    body = dict(
        destination=destination,
        date=day.isoformat(),
        time=request.time,
        edition=status["edition"],
        typical=request.typical,
        feeds=sorted(feeds),
    )
    single = isinstance(request, JourneyRequest)
    if isinstance(request, JourneyRequest):
        origins = [transit_geo.resolve(root, request.origin)]
        body["origin"] = origins[0]
    else:
        borough = request.borough.strip().upper()
        if borough and borough not in BOROUGHS:
            raise ValueError("Choose an NYC borough.")
        if selection is not None:
            origins = selection
            if not origins:
                raise transit_geo.UnresolvedPlace("No public anchors in the requested geography.")
        elif request.origins:
            origins = [transit_geo.resolve(root, name) for name in request.origins]
        else:
            origins = [
                p for p in transit_geo.anchors(root) if not borough or p["borough"] == borough
            ]
            notes.append("One public stop per sampled residential NTA, not an apartment guarantee.")
        notes.append("Departures +0/+15/+30 min; all three must fit. Transfers = sample maximum.")
        body["checked"] = len(origins)
        body["limit_min"] = request.limit_min
        body["departures"] = [clock(epoch + s * 900) for s in range(3)]
    if request.preference == "less_walking":
        notes.append("Ranks by duration plus twice walking time.")
    if request.preference == "fewer_transfers":
        notes.append("Ranks by transfers first, then duration.")
    if not CONCURRENT.acquire(timeout=15):
        raise TimeoutError("Timetable busy")
    try:
        net = network(root)
        paths = net.scan(
            request, day, epoch, origins, destination, 1 if single else 3, request.typical
        )
        if isinstance(request, JourneyRequest):
            body["journeys"] = [
                net.itinerary(p, epoch, origins[0], destination, request.walk_m)
                for p in net.options(paths[0, 0])
            ]
            if not body["journeys"]:
                notes.append("No verified path within 4 hours. Check coverage, access and modes.")
        else:
            body["rows"] = _summary(
                net, origins, paths, request, include_misses=selection is not None
            )
            body["complete_samples"] = sum(
                all(paths[i, s] for s in range(3)) for i in range(len(origins))
            )
    finally:
        CONCURRENT.release()
    notes.append("Stop endpoints assume ready to board. Walks include access estimates.")
    return {**body, "note": " ".join(notes)}


def journey(**kwargs: Any) -> dict:
    return plan(JourneyRequest.model_validate(kwargs))


def compare(**kwargs: Any) -> dict:
    return plan(CommuteRequest.model_validate(kwargs))
