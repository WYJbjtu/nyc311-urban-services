"""Typed transit projections. Geometry, raw feeds and commercial joins stay local."""

import re
from datetime import date as Day
from datetime import timedelta
from typing import Annotated, Literal
from urllib.parse import urlencode

from pydantic import Field, StrictBool, StrictInt, field_validator

from backend.app.ai import candidate_plans, journey_review
from backend.app.ai.area_comparison import Comparison, Criteria
from backend.app.ai.geography import PublicArea
from backend.app.ai.privacy import public_question
from backend.app.ai.semantic import InvalidAction
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.query import Parameters

Mode = Literal["subway", "sir", "bus", "mnr", "lirr", "ferry"]
Name = Annotated[str, Field(min_length=1, max_length=160)]


class Transit(Parameters):
    operation: (
        Literal["journey", "compare", "nearby", "search", "coverage", "history", "live"] | None
    ) = None
    kind: Literal["daily", "monthly", "yoy", "station", "bus", "profile", "reliability"] | None = (
        None
    )
    metric: Literal["cjtp", "wait", "travel", "journey", "otp", "incidents", "major"] = "cjtp"
    mode: Mode | None = None
    station: Name | None = None
    start: str | None = Field(None, pattern=r"^20\d\d-\d\d-\d\d$")
    end: str | None = Field(None, pattern=r"^20\d\d-\d\d-\d\d$")
    months: StrictInt | None = Field(None, ge=1, le=120)
    period: Literal["peak", "offpeak"] = "peak"
    hour: StrictInt | None = Field(None, ge=0, le=23)
    reliability: StrictBool = False
    alternatives: StrictBool = False
    previous: StrictInt | None = Field(None, ge=1)
    origin: Name | None = None
    origins: list[Name] = []
    add_origins: list[Name] = []
    remove_origins: list[Name] = []
    districts: list[StrictInt] = []
    criteria: Criteria | None = None
    destination: Name | None = None
    borough: Literal[*BOROUGHS] | None = None
    date: str | None = Field(None, pattern=r"^20\d\d-\d\d-\d\d$")
    day: Literal["weekday", "saturday", "sunday", "weekend"] | None = None
    time: str = Field("08:00", pattern=r"^(?:[01]\d|2[0-3]):[0-5]\d$")
    modes: list[Mode] = []
    preference: Literal["fastest", "fewer_transfers", "less_walking"] = "fastest"
    max_transfers: StrictInt = Field(3, ge=0, le=5)
    walk_m: StrictInt = Field(1000, ge=0, le=2500)
    limit_min: StrictInt = Field(40, ge=1, le=240)
    typical: StrictBool | None = None
    route: str = Field("", max_length=512, pattern=r"^[\w .+,-]*$")
    radius: StrictInt = Field(800, ge=100, le=2000)

    @field_validator("districts")
    @classmethod
    def district_ids(cls, values: list[int]) -> list[int]:
        if any(d not in DISTRICTS for d in values):
            raise ValueError("Unknown district")
        return values

    @field_validator("origin", "origins", "destination", "station", "add_origins", "remove_origins")
    @classmethod
    def public(cls, value: str | list[str] | None) -> str | list[str] | None:
        for name in value if isinstance(value, list) else [value]:
            if (
                name
                and not public_question(name)
                and not re.fullmatch(
                    r"(?:bronx|brooklyn|manhattan|queens|staten|mtabs):\d{1,7}|place:[0-9a-f]{20}",
                    name,
                )
            ):
                raise ValueError("Use a public place or transit stop only")
        return value

    def apply(self, prior: list["Transit"]) -> "Transit":
        if not self.previous:
            if not self.operation:
                raise InvalidAction("Specify transit operation or previous (1-based).")
            return self
        if self.previous > len(prior):
            raise InvalidAction("Select a valid previous_transit action (1-based).")
        base = prior[self.previous - 1].model_dump()
        if "walk_m" not in prior[self.previous - 1].model_fields_set:
            base.pop("walk_m")
        if self.months:
            base.update(start=None, end=None)
        elif self.start or self.end:
            base.update(months=None)
        patch = self.model_dump(exclude_unset=True)
        if base["operation"] != "history":
            if self.day and self.date:
                raise InvalidAction("Choose a typical weekday/weekend or an exact service date.")
            if self.day:
                base.update(date=None, typical=True)
            elif "date" in patch:
                base.update(day=None, typical=False if self.date else None)
        if "origins" in patch or "origin" in patch:
            base.update(origin=None, origins=[], add_origins=[], remove_origins=[])
        if "mode" in patch or "modes" in patch:
            # A pending unresolved selector may still use singular mode.
            base.update(mode=None, modes=[])
        if self.operation and self.operation != base["operation"]:
            raise InvalidAction(
                "Use previous for edits of the same operation. Start other tools independently."
            )
        if self.criteria is not None:
            patch["criteria"] = self.criteria.revise(base["criteria"] or {})
        if self.add_origins or self.remove_origins:
            patch.update(candidate_plans.revise_origins(base, self))
        try:
            return Transit.model_validate({**base, **patch, "previous": None})
        except ValueError:
            raise InvalidAction(
                "Check revised selectors and period. Preserve unrelated constraints."
            ) from None

    def public_action(self) -> dict:
        action = self.model_dump(exclude_defaults=True)
        if self.operation in {"compare", "journey"}:
            action.update(time=self.time, max_transfers=self.max_transfers)
            if self.operation == "compare":
                action["limit_min"] = self.limit_min
        return action

    def service_date(self, default: str) -> str:
        if self.date:
            return Day.fromisoformat(self.date).isoformat()
        day = Day.fromisoformat(default)
        if self.day in {"saturday", "weekend", "sunday"}:
            weekday = 6 if self.day == "sunday" else 5
            day += timedelta(days=(weekday - day.weekday()) % 7)
        return day.isoformat()


def remember(
    current: list[Transit], previous: list[Transit], pending: Transit | None, continuing: bool
) -> list[Transit]:
    """Keep schedule selectors through side investigations, never prices or live evidence."""
    actions = ([pending] if pending else []) + current
    if not actions:
        return previous if continuing else []
    # A check of current alerts or historical context must not erase the trip it describes.
    retained = {"journey", "compare"}
    if all(t.operation in {"live", "search"} for t in actions):
        retained.add("history")
    for action in actions:
        retained.discard(action.operation)
    return actions + [old for old in previous if old.operation in retained]


class Leg(Parameters):
    mode: str
    route: str
    from_name: str
    to_name: str
    headsign: str
    departure: str
    arrival: str
    minutes: float
    wait_min: float


class TransitRow(Parameters):
    label: str
    stop_id: str | None = None
    metrics: dict[str, float | None] = {}
    routes: list[str] = []
    borough: str | None = None
    district: int | None = None
    mode: str | None = None
    samples: list[float | None] = []
    period: str | None = None
    day: str | None = None
    category: str | None = None
    effects: list[str] = []
    arrival: str | None = None
    departure: str | None = None
    direction: str | None = None
    feed_time: str | None = None
    within: bool | None = None
    legs: list[Leg] = []
    link: str = ""
    area: PublicArea | None = Field(None, exclude=True)


class TransitResult(Parameters):
    id: str
    query: Transit
    date: str
    edition: str
    note: str
    destination: str = ""
    checked: int = 0
    access_issue: str | None = None
    extended_access: bool = False
    rows: list[TransitRow] = []
    site: PublicArea | None = Field(None, exclude=True)
    plan: dict | None = Field(None, exclude=True, repr=False)
    comparison: Comparison | None = Field(None, repr=False)

    def public(self) -> dict:
        # No route geometry, coordinates, raw operator data, internal links, or rent-derived
        # selections. Order here and in memory is *only* the network engine's order.
        size = (
            12
            if self.query.operation == "compare"
            else 48
            if self.query.operation == "history"
            else 30
        )
        # Explicit allowlist: no comparison, markets, order, offer availability or map points.
        overview = {}
        if self.query.operation == "journey" and 1 < len(self.rows) <= size:
            overview["low_to_high"] = journey_review.low_to_high(self)
        if self.comparison is not None:
            overview = {
                "district_window": [self.comparison.start, self.comparison.end],
                "within_schedule": sum(r.within is True for r in self.rows),
                "screen": "local_only",
            }
            if self.comparison.criteria.rent and not (self.query.origins or self.query.origin):
                # A prefix of the fastest routes is not a representative housing shortlist.
                # The browser receives the entire comparison, even on a budget-only edit.
                # No outcome of the commercial join controls this projection, even emptiness.
                size = 0
                overview["screen"] = (
                    "Full candidate rows are rendered on device, NOT absent. "
                    "Give practical prioritization; do not name candidates or claim matches."
                )
                overview["public_measures"] = sorted({key for r in self.rows for key in r.metrics})
        return {
            **overview,
            **({"access_issue": self.access_issue} if self.access_issue else {}),
            **({"extended_access": True} if self.extended_access else {}),
            "id": self.id,
            "action": self.query.public_action(),
            "date": self.date,
            "destination": self.destination,
            "note": self.note,
            "checked": self.checked,
            "total_rows": len(self.rows),
            "rows": [
                {
                    "row": f"{self.id}.{i}",
                    **r.model_dump(exclude={"link"}, exclude_none=True, exclude_defaults=True),
                }
                for i, r in enumerate(self.rows[:size], 1)
            ],
        }


def reliability_actions(result: TransitResult) -> list[Transit]:
    """Join official service labels for *all* options, independent of local rental selection."""
    from backend.app.services import transit_identity, transit_store

    identity = transit_identity.network(transit_store.active())
    services = {(leg.mode, leg.route) for r in result.rows for leg in r.legs if leg.mode != "walk"}
    if result.plan:
        services.update(
            (b["mode"], b["route"])
            for row in candidate_plans.visible(result.plan, result.query)["rows"]
            for b in row["boardings"]
        )
    actions = []
    for mode in ("subway", "bus", "lirr", "mnr", "sir"):
        labels = sorted(
            {
                route
                for row in result.rows
                for route in row.routes
                if (mode, route.upper()) in identity.labels
                and (not services or (mode, route) in services)
                and not (mode in {"lirr", "mnr"} and route.isdecimal())
            }
        )
        if labels:
            actions.append(
                Transit(
                    operation="history",
                    kind="reliability",
                    mode=mode,
                    route=",".join(labels),
                    metric="cjtp" if mode in {"subway", "bus"} else "otp",
                    months=1,
                )
            )
    return actions


def public_area(stop: dict, name: str) -> PublicArea | None:
    """Only a locally assigned, regular NYC district can scope housing evidence."""
    code = stop.get("district")
    if code not in DISTRICTS or DISTRICTS[code][0] != stop.get("borough"):
        return None
    return PublicArea(
        name=name,
        borough=stop["borough"],
        district=code,
        note="Public transit reference point; district context, not a catchment.",
        anchor=(stop["lon"], stop["lat"]),
        transit_stop=stop["id"] if stop.get("mode") != "place" else None,
    )


def map_link(params: dict, origin: str, destination: str) -> str:
    """Compatibility name; link to scheduled analysis, never the archived atlas."""
    return "#/quick-analysis?" + urlencode(
        {
            "metric": "transit",
            **params,
            "origin": origin,
            "destination": destination,
            "modes": ",".join(params["modes"]),
            "typical": str(params["typical"]).lower(),
        }
    )


def _access_issue(plan: dict, query: Transit, meters: int) -> str | None:
    """Differentiate an unreachable station connection from a missing place.

    A geometric nearest neighbour is not proof of access. Ask the same walking
    graph and accepted service calendar used by the route scanner.
    """
    from backend.app.services import transit_geo, transit_router, transit_store

    root = transit_store.active()
    board = transit_geo._board(root, plan["date"])
    allowed = set().union(*(board.match(mode, "") for mode in query.modes or [""]))
    if not allowed:
        return "service_calendar"
    net = transit_router.network(root)
    for role in ("origin", "destination"):
        point = plan[role]
        if not any(
            allowed.intersection(board.stops.get(net.ids[i], ())) for i in net.access(point, meters)
        ):
            return role + "_access"
    return None


def analyze(
    query: Transit, eid: str, candidates: dict[str, PublicArea], *, reuse: dict | None = None
) -> TransitResult:
    from backend.app.services import transit, transit_geo, transit_store

    def point(name: str | None) -> str | None:
        if name in candidates:
            area = candidates[name]
            return area.transit_stop or transit_geo.register(area)["id"]
        return name

    query = query.model_copy(
        update={
            "station": point(query.station),
            "origin": point(query.origin),
            "destination": point(query.destination),
            "origins": [point(name) for name in query.origins],
            "add_origins": [point(name) for name in query.add_origins],
            "remove_origins": [point(name) for name in query.remove_origins],
        }
    )
    if query.mode and query.operation in {"search", "nearby", "journey", "compare"}:
        if query.modes and query.modes != [query.mode]:
            raise InvalidAction("Supply one consistent list of timetable modes.")
        query = query.model_copy(update={"modes": [query.mode], "mode": None})
    if query.operation != "compare" and (
        query.criteria is not None or query.districts or query.add_origins or query.remove_origins
    ):
        raise InvalidAction("Candidate criteria and origin edits belong to operation compare only.")
    root, manifest = transit_store.accepted()
    feed = manifest["status"]
    if query.operation in {"history", "live"}:
        from backend.app.ai.transit_context import history, live

        if query.operation == "live":
            return live(query, eid, root)
        return history(query, eid, root, feed["default_date"])
    day = query.service_date(feed["default_date"])
    typical = query.typical if query.typical is not None else not query.date
    result = TransitResult(
        id=eid, query=query, date=day, edition=feed["edition"], note="Scheduled only, not live."
    )
    if query.operation == "coverage":
        result.note = (
            "GTFS record counts, including platforms. Regular and supplemented subway are "
            "alternatives, not simultaneous service. Date spans are not daily service."
        )
        result.rows = [
            TransitRow(
                label=f"{f['name']} · {f['start']} – {f['end']} · {f['version']}"
                if f["available"]
                else f["name"] + " · unavailable",
                metrics={k: f[k] for k in ("trips", "stops", "routes")} if f["available"] else {},
            )
            for f in feed["feeds"]
        ]
        return result
    if query.operation in {"nearby", "search"}:
        if len(query.modes) > 1:
            raise InvalidAction("Nearby and search take a single mode or all modes.")
        mode = next(iter(query.modes), "")
        if query.operation == "nearby":
            if not query.origin:
                raise InvalidAction("Use origin for nearby service discovery.")
            stop = transit_geo.resolve(root, query.origin)
            data = transit_geo.nearby(root, stop["id"], day, mode, query.radius)
            result.destination = stop["name"]
            result.site = public_area(stop, stop["name"])
            result.note = "Straight-line proximity only, not walking distance. Scheduled, not live."
        else:
            if not query.origin and not query.route:
                raise InvalidAction("Search by English public name in origin or by route.")
            data = transit_geo.search(root, query.origin or "", mode, query.route, day)
        for p in data["places"]:
            area = public_area(p, p["name"])
            result.rows.append(
                TransitRow(
                    label=p["name"],
                    mode=p["mode"],
                    stop_id=p["id"],
                    routes=p["routes"],
                    link="#/quick-analysis?"
                    + urlencode({"metric": "transit", "station": p["id"], "date": day})
                    if p["mode"] != "place"
                    else "",
                    metrics={"distance_m": p["distance_m"]} if "distance_m" in p else {},
                    area=area,
                    borough=p.get("borough"),
                    district=p.get("district"),
                )
            )
        for r in data.get("routes", []):
            result.rows.append(TransitRow(label=r["name"], mode=r["mode"], routes=[r["route"]]))
        return result
    if not query.destination:
        raise transit_geo.UnresolvedPlace("Choose a public destination for the commute.")
    options = {
        "date": day,
        "time": query.time,
        "modes": query.modes,
        "preference": query.preference,
        "max_transfers": query.max_transfers,
        "walk_m": query.walk_m,
        "typical": typical,
    }
    if query.operation == "journey":
        if not query.origin:
            raise transit_geo.UnresolvedPlace("Choose an origin or use compare for discovery.")
        plan = transit.journey(**options, origin=query.origin, destination=query.destination)
        if not plan["journeys"]:
            problem = _access_issue(plan, query, query.walk_m)
            if problem in {"origin_access", "destination_access"}:
                # Only widen the engine's implicit access search. Explicit user
                # limits are hard constraints, including a stated 1 km.
                if (
                    "walk_m" not in query.model_fields_set
                    and query.walk_m == 1000
                    and not _access_issue(plan, query, 2500)
                ):
                    options["walk_m"] = 2500
                    plan = transit.journey(
                        **options, origin=query.origin, destination=query.destination
                    )
                    result.extended_access = True
                    result.query = query.model_copy(update={"walk_m": 2500})
                    plan["note"] += (
                        " No connection within the default 1 km. Conditional alternative"
                        " with verified street access up to 2.5 km per end."
                    )
                    problem = None
                else:
                    plan["note"] += (
                        f" Both places resolved. No verified walking connection at the"
                        f" {problem.split('_')[0]} to a requested service within {query.walk_m} m."
                    )
            elif problem == "service_calendar":
                plan["note"] += " No matching mode on the published service calendar."
            result.access_issue = problem if not plan["journeys"] else None
        a, b = plan["origin"], plan["destination"]
        for index, journey in enumerate(plan["journeys"]):
            result.rows.append(
                TransitRow(
                    label=f"{a['name']} → {b['name']}",
                    metrics={
                        k: journey[k]
                        for k in ("minutes", "ride_min", "walk_min", "wait_min", "transfers")
                    },
                    routes=[leg["route"] for leg in journey["legs"] if leg["mode"] != "walk"],
                    legs=[Leg(**{k: leg[k] for k in Leg.model_fields}) for leg in journey["legs"]],
                    link=map_link({**options, "alternative": index}, a["id"], b["id"]),
                )
            )
    else:
        if (
            query.criteria is not None
            or query.districts
            or query.add_origins
            or query.remove_origins
        ):
            result.plan = (
                candidate_plans.relimit(reuse, query)
                if reuse and reuse["edition"] == feed["edition"] and reuse["date"] == day
                else candidate_plans.discover(root, query, options)
            )
            plan = candidate_plans.visible(result.plan, query)
        else:
            plan = transit.compare(
                **options,
                origins=query.origins or ([query.origin] if query.origin else []),
                destination=query.destination,
                borough=query.borough or "",
                limit_min=query.limit_min,
            )
        result.checked = plan["checked"]
        for row in plan["rows"]:
            a = row["origin"]
            label = " · ".join(dict.fromkeys(filter(None, [row["area"], a["name"]])))
            result.rows.append(
                TransitRow(
                    label=label,
                    stop_id=a["id"],
                    metrics={k: row[k] for k in ("min", "median", "max", "transfers")},
                    routes=row["routes"],
                    within=row["within"],
                    samples=row["samples"],
                    borough=a.get("borough"),
                    district=a.get("district"),
                    area=public_area(a, label),
                    link=map_link(options, a["id"], plan["destination"]["id"]),
                )
            )
    result.destination = plan["destination"]["name"]
    result.note = plan["note"]
    result.edition = plan["edition"]
    return result
