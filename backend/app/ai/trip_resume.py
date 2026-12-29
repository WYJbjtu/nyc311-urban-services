"""Bind public choices to one endpoint of a branch-local validated travel request.

Display labels are never sent back to a resolver as selectors. Anchors and GTFS
identities are held in the server's existing per-turn discovery snapshot.
"""

import re
import sqlite3
from typing import TYPE_CHECKING, Literal

from backend.app.ai import endpoints, places
from backend.app.ai.geography import PARENT, PublicArea, extract, from_catalogue
from backend.app.ai.privacy import public_question
from backend.app.ai.transit_tools import Transit
from backend.app.db.edition import research
from backend.app.services import transit_geo, transit_store

if TYPE_CHECKING:
    from backend.app.ai.decisions import Reply
    from backend.app.ai.workspace import Workspace


type Role = Literal["origin", "destination"]
type Options = tuple[Role, list[PublicArea]]
ROLES: tuple[Role, ...] = ("origin", "destination")


def _matches(name: str, trip: Transit) -> list[PublicArea]:
    """Retain only verified, exact alternatives. Partial matches remain discovery hints."""
    sites = places._index()[1].get(places._normalize(name), set())
    if len(sites) > 1 and frozenset(sites) in endpoints._campuses():
        return [from_catalogue(p) for p in sorted(sites, key=lambda p: (p.name, p.borough))]
    if not research():
        return []
    root, manifest = transit_store.accepted()
    try:
        transit_geo.resolve(root, name)
        return []
    except transit_geo.AmbiguousPlace:
        pass
    except transit_geo.UnresolvedPlace:
        return []
    day = trip.service_date(manifest["status"]["default_date"])
    ids = set(transit_geo.stop_ids(root, name))
    options = []
    for p in transit_geo.search(root, name, date=day)["places"]:
        if p["id"] not in ids or not p.get("borough"):
            continue
        label = f"{p['name']} · {p['mode']} · " + "/".join(p["routes"])
        options.append(
            PublicArea(
                name=label,
                borough=p["borough"],
                district=p.get("district"),
                note="Verified timetable stop and scheduled services.",
                transit_stop=p["id"],
                anchor=(p["lon"], p["lat"]),
            )
        )
    return options


def options(trip: Transit) -> Options | None:
    """Resolve a single missing slot. Never form a cross product of two unknown ends."""
    for role in ROLES:
        name = getattr(trip, role)
        if not name:
            continue
        try:
            matches = _matches(name, trip)
        except (OSError, ValueError, sqlite3.Error):
            continue
        if matches:
            return role, matches
    return None


def _station_pair(message: str) -> tuple[str, str] | None:
    """Recover two public selectors only when each whole name resolves locally."""
    match = re.search(
        r"(?:\bfrom\b|从)\s*(.+?)\s*(?:\bto\b|去|到|前往)\s*([^,，。!?？;；]+)",
        message,
        re.I,
    )
    if not match:
        return None
    selectors = []
    for endpoint in match.groups():
        name = re.split(
            r"\s+by (?:subway|bus)\b|\s+(?:at|on) (?:\d\d?:\d\d|20\d\d-)|[，,]",
            endpoint,
            flags=re.I,
        )[0].strip()
        if not name or not public_question(name):
            return None
        try:
            root = transit_store.active()
            stop = transit_geo.resolve(root, name)
            selectors.append(stop["id"])
        except transit_geo.AmbiguousPlace:
            # A verified ambiguous selector is still pending, never take hit 1.
            selectors.append(name)
        except (OSError, ValueError, sqlite3.Error):
            return None
    return selectors[0], selectors[1]


def _provisional(ws: "Workspace") -> Transit | None:
    """Capture an unambiguous from/to pair when the planner clarified before routing.

    Only store selectors found in the local catalogue. Never turn the raw text
    between two prepositions into a future tool argument.
    """
    text = places._normalize(ws.message)
    pattern, index = places._index()
    pairs: list[tuple[int, int, str]] = []
    for match in pattern.finditer(text):
        names = index[match[0]]
        if len(names) == 1:
            name = next(iter(names)).name
        elif frozenset(names) in endpoints._campuses():
            name = match[0]
        else:
            return None
        pairs.append((match.start(), match.end(), name))
    if len(pairs) == 1 and research():
        # Station spelling in the user's question can differ in word order from
        # a timetable. Only an exact unique identity qualifies as an anchor.
        prefix = text[: pairs[0][0]]
        match = re.search(
            r"(?:\bfrom\b|从|起点)\s*([a-z0-9 ]+?)\s*(?:站|出发|前往|去|到|\bto\b)", prefix
        )
        if match:
            try:
                stop = transit_geo.resolve(transit_store.active(), match[1].strip())
            except (OSError, ValueError, sqlite3.Error):
                return None
            pairs.insert(0, (match.start(1), match.end(1), stop["id"]))
    if len(pairs) < 2 and research() and (found := _station_pair(ws.message)):
        limits = endpoints.pending_limits(ws.message, ws.prior.pending_trip_limits)
        q = Transit(operation="journey", origin=found[0], destination=found[1])
        return endpoints.resume_limits(q, ws.message, limits)
    if len(pairs) != 2:
        return None
    first, second = pairs
    direction = text[first[1] : second[0]]
    if re.search(r"\bto\b|去|到|前往|终点", direction):
        origin, destination = first[2], second[2]
    elif re.search(r"\bfrom\b|从|起点", direction):
        origin, destination = second[2], first[2]
    else:
        return None
    limits = endpoints.pending_limits(ws.message, ws.prior.pending_trip_limits)
    q = Transit(operation="journey", origin=origin, destination=destination)
    return endpoints.resume_limits(q, ws.message, limits)


def _label(p: PublicArea) -> str:
    return f"{p.name} ({p.borough.title()})"


def offer(ws: "Workspace", reply: "Reply", zh: bool) -> None:
    """Attach only choices backed by the conversation's verified public identities."""
    if not reply.pending or reply.pending.slot != "area":
        return
    discovery = ws.discovery
    if "transit" not in ws.trace.objectives and not ws.pending_transit:
        reply.choices = {
            key: _label(p)
            for key, p in discovery.candidates.items()
            if p.kind != "street"
            and not p.note.startswith("Partial name")
            and public_question(_label(p))
        }
        return
    trip = ws.pending_transit
    if trip is None and ws.prior.pending_role and ws.prior.previous_transit:
        trip = ws.prior.previous_transit[0]
    if not trip:
        trip = _provisional(ws)
    if not trip or trip.operation not in {"journey", "compare"}:
        return
    ws.pending_transit = trip
    group = options(trip)
    if group is None and trip.origin and trip.destination:
        # The model may ask to confirm an explicitly specified, verified
        # destination before its first tool call. Bind only a unique referent.
        sites = places._index()[1].get(places._normalize(trip.destination), set())
        if len(sites) == 1:
            site = next(iter(sites))
            if site.name in reply.answer or any(
                p.name == site.name for p in places.find_places(reply.answer)
            ):
                group = "destination", [from_catalogue(site)]
    if group is None:
        # A single verified result explicitly offered for confirmation. A generic
        # "yes" must never silently select one among multiple possible sites.
        unknown = [role for role in ROLES if not getattr(trip, role)]
        if len(unknown) != 1 or (unknown == ["origin"] and trip.operation == "compare"):
            return
        group = (
            unknown[0],
            [
                p
                for p in discovery.candidates.values()
                if p.kind != "street"
                and not p.note.startswith("Partial name")
                and p.name in reply.answer
            ],
        )
    role, candidates = group
    if not candidates:
        return
    ws.pending_role = role
    reply.choices = {discovery.add(p): _label(p) for p in candidates if public_question(_label(p))}
    if reply.choices and not any(p.name in reply.answer for p in candidates):
        reply.answer += (
            (" 可选地点有" if zh else " Options include ")
            + " · ".join(reply.choices.values())
            + ("。" if zh else ".")
        )


def _selection(message: str, candidates: dict[str, PublicArea]) -> str | None:
    text = places._normalize(message)
    if re.fullmatch(r"(?:yes|confirm(?:ed)?|correct|ok(?:ay)?|确定|确认|是的?|对|好的?)", text):
        return next(iter(candidates)) if len(candidates) == 1 else None
    if re.search(r"\b(?:not|no|or|either|neither|unsure|instead of)\b|不|或|还是|没定", text):
        return None
    ordinal = re.fullmatch(
        r"(?:the |选|选择)?(?:第)?(first|second|third|[一二三]|[1-9])(?:个| one| option)?", text
    )
    if ordinal:
        ranks = {"first": 1, "second": 2, "third": 3, "一": 1, "二": 2, "三": 3}
        n = ranks.get(ordinal[1]) or int(ordinal[1])
        return list(candidates)[n - 1] if n <= len(candidates) else None
    # Match only within the displayed set. A short campus qualifier can overlap
    # an unrelated landmark, so it must not become a new global place lookup.
    keys = set()
    for key, p in candidates.items():
        if text in {key.casefold(), places._normalize(_label(p)), places._normalize(p.name)}:
            return key
        if places._normalize(p.name) in text:
            keys.add(key)
        for sites, aliases in endpoints._campuses().items():
            if any(site.name == p.name for site in endpoints._qualifiers(sites, aliases, text)):
                keys.add(key)
    if not keys:
        service = re.fullmatch(
            r"(?:the |坐|乘|选|选择)?([a-z0-9]{1,4})(?:号?线| (?:train|line))?", text
        )
        if service:
            keys = {
                key
                for key, p in candidates.items()
                if p.transit_stop and service[1].upper() in p.name.split(" · ")[-1].split("/")
            }
    if not keys and re.fullmatch(
        r"(?:选|去|我要|就是|改成|the |i mean |in )?@(?:那个|的|校区|的校区| one| campus)?",
        PARENT.sub("@", text.upper()).lower(),
    ):
        boroughs = extract(message).parents
        keys = {key for key, p in candidates.items() if p.borough in boroughs}
    return next(iter(keys)) if len(keys) == 1 else None


async def resume(ws: "Workspace", choice: str | None) -> bool:
    """Execute a resolved selector immediately, before asking the model for synthesis."""
    from backend.app.ai.decisions import Decision

    prior = ws.prior
    if not prior.pending_role or not prior.previous_transit or not prior.pending_choices:
        return False
    options = {key: prior.pending_places[key] for key in prior.pending_choices}
    key = choice or _selection(ws.message, options)
    if key not in options:
        return False
    role = prior.pending_role
    ws.bound_endpoint = role, key
    ws.objective.locate([options[key]])
    await ws.run(
        Decision(goals=["transit"], purpose="resume", transit=[Transit(previous=1, **{role: key})])
    )
    ws.trace.record(
        "endpoint_bound",
        role=role,
        method="ui" if choice else "text",
        measured=any(t.rows for t in ws.transit),
    )
    if ws.transit:
        ws.trace.evidence_reuse.append("public_endpoint")
        ws.trace.resumed = True
    return True


def consolidate(ws: "Workspace", trips: list[Transit]) -> list[Transit]:
    """A complete, explicitly proposed set of sibling sites is a conditional batch.

    This covers planners using one journey per verified campus. A guessed subset
    still takes the ordinary confirmation path, as do unequal constraints.
    """
    if not 2 <= len(trips) <= 4 or any(
        t.operation != "journey" or t.previous or t.alternatives for t in trips
    ):
        return trips
    for role in ROLES:
        if len({t.model_dump_json(exclude={role}) for t in trips}) != 1:
            continue
        first, prompt = endpoints.confirm(trips[0], ws.message, None, ws.discovery.candidates)
        if not prompt:
            continue
        group = places._index()[1].get(places._normalize(getattr(first, role) or ""), set())
        if len(group) != len(trips) or frozenset(group) not in endpoints._campuses():
            continue
        selected = set()
        for t in trips:
            label = getattr(t, role) or ""
            if area := ws.discovery.candidates.get(label):
                label = area.name
            name, _, borough = label.partition(",")
            sites = {
                site
                for site in places._index()[1].get(places._normalize(name), set())
                if not borough or site.borough == borough.strip().upper()
            }
            if len(sites) == 1:
                selected.update(sites)
        if selected == group:
            return [first.model_copy(update={"alternatives": True})]
    return trips


def variants(ws: "Workspace", action: Transit) -> list[Transit]:
    """A bounded *ambiguity set*, independent of the model's tool/iteration budget."""
    if not action.alternatives or re.search(
        r"先(?:让|由)?我?(?:自己)?(?:选|确认)|(?:等|待)我(?:选|确认)|先问我|"
        r"\b(?:ask me first|ask me (?:which|to choose|before)|let me (?:choose|pick|select)|"
        r"wait for my (?:selection|choice|confirmation))\b",
        ws.message,
        re.I,
    ):
        # A conditional comparison is optional. Respect an explicit request
        # to choose a site before calculating, even if the planner proposed both.
        return []
    candidate = action.apply(ws.prior.previous_transit)
    if candidate.operation != "journey":
        return []
    trip, _ = endpoints.confirm(candidate, ws.message, None, ws.discovery.candidates)
    selected = options(trip)
    if not selected:
        return []
    role, areas = selected
    if not 2 <= len(areas) <= 4:
        return []
    return [
        trip.model_copy(update={role: ws.discovery.add(p), "alternatives": False}) for p in areas
    ]
