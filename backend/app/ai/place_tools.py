"""Local-first public-name discovery. Only the planner selects among verified candidates.

A candidate handle is scoped to one investigation. Neither names provided by the
model nor geometry are analytics filters. Online fallback is scoped to public venues.
"""

import asyncio
import re
from dataclasses import dataclass, field
from time import perf_counter
from typing import Literal, Self

from pydantic import Field, field_validator, model_validator

from backend.app.ai.geography import PublicArea, from_catalogue
from backend.app.ai.geosearch import campus_context, fallback
from backend.app.ai.places import catalogue_search
from backend.app.ai.privacy import public_question
from backend.app.ai.resources import Meter
from backend.app.ai.telemetry import milliseconds
from backend.app.db.edition import research
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.query import Parameters


class PlaceSearch(Parameters):
    name: str = Field(min_length=2, max_length=160)
    borough: Literal[*BOROUGHS] | None = None

    @field_validator("name")
    @classmethod
    def public_name(cls, value: str) -> str:
        if len(value.splitlines()) != 1 or not public_question(value):
            raise ValueError("Search by public name only")
        return " ".join(value.split())

    @model_validator(mode="after")
    def qualifiers(self) -> Self:
        # A separate geographic hint is a local filter, never conversation context
        # appended to an outbound search. Do not strip unknown/out-of-city qualifiers.
        parts = [s.strip() for s in self.name.split(",")]
        while len(parts) > 1 and parts[-1].upper() in {"NY", "NYC", "NEW YORK", "NEW YORK CITY"}:
            parts.pop()
        if len(parts) > 1 and parts[-1].upper() in BOROUGHS:
            borough = parts.pop().upper()
            if self.borough and self.borough != borough:
                raise ValueError("Conflicting borough hints")
            self.borough = borough
        self.name = ", ".join(parts)
        if len(self.name) < 2 or not public_question(self.name):
            raise ValueError("Use a public name")
        return self


def _station_candidates(term: PlaceSearch) -> list[PublicArea]:
    """Offer current timetable platforms/stops for public-area investigations too."""
    if not research() or not re.search(r"\b(?:station|bus stop|ferry terminal)\b", term.name, re.I):
        return []
    from backend.app.ai.transit_tools import public_area
    from backend.app.services import transit_geo, transit_store

    try:
        root, manifest = transit_store.accepted()
        name = re.sub(
            r"\s+(?:subway station|station|bus stop|ferry terminal)$", "", term.name, flags=re.I
        )
        if len(name) < 2:
            return []
        mode = next(
            (
                k
                for term_type, k in (
                    ("subway", "subway"),
                    ("bus stop", "bus"),
                    ("ferry", "ferry"),
                    ("lirr", "lirr"),
                    ("metro-north", "mnr"),
                )
                if term_type in term.name.lower()
            ),
            "",
        )
        query = f"{name}, {term.borough}" if term.borough else name
        found = transit_geo.search(root, query, mode, date=manifest["status"]["default_date"])
    except (OSError, ValueError):
        return []  # The public catalogue also works without a local timetable edition.
    candidates = []
    for stop in found["places"]:
        if stop["mode"] == "place":
            continue
        label = f"{stop['name']} · {stop['mode']} · " + "/".join(stop["routes"])
        if place := public_area(stop, label):
            candidates.append(place)
    return candidates


def search(term: PlaceSearch) -> list[PublicArea]:
    # Imports are local: optional indexes aren't opened by the launcher or /health.
    from backend.app.ai.discovery import search_public
    from backend.app.ai.streets import search_streets

    features = search_public(term.name, term.borough)
    streets = search_streets(term.name, term.borough)
    points = [from_catalogue(p) for p in catalogue_search(term.name, term.borough)]
    if streets:
        # Do not let partially matching transit stations displace real roads.
        points = [p for p in points if not p.name.endswith(" station")]
        features = [p for p in features if not p.note.startswith("Partial name")]
    # Prefer a verified footprint over a single reference point for the same name.
    # Otherwise retain different sites (including campuses) as distinct options.
    areas = [p for p in features if p.kind in {"area", "neighborhood"}]
    found = {}
    for p in [*_station_candidates(term), *areas, *points, *streets, *features]:
        if term.borough and p.borough != term.borough:
            continue
        codes = [*p.nearby, *([p.district] if p.district is not None else [])]
        if p.borough not in BOROUGHS or any(
            c not in DISTRICTS or DISTRICTS[c][0] != p.borough for c in codes
        ):
            continue
        key = (p.name.casefold(), p.borough, p.district, tuple(p.nearby), p.transit_stop)
        found.setdefault(key, campus_context(p))
    return list(found.values())


@dataclass
class Discovery:
    candidates: dict[str, PublicArea] = field(default_factory=dict)
    results: list[list[str]] = field(default_factory=list)
    pending_roads: dict[str, PublicArea] = field(default_factory=dict)
    searched: set[tuple[str, str | None]] = field(default_factory=set)

    def add(self, p: PublicArea) -> str:
        for key, candidate in self.candidates.items():
            if candidate == p:
                return key
        key = f"P{len(self.candidates) + 1}"
        self.candidates[key] = p
        return key

    def resume(self, choices: dict[str, PublicArea]) -> None:
        self.candidates = choices.copy()
        roads = [p for p in choices.values() if p.kind == "street"]
        if len({p.name for p in roads}) == 1:
            self.pending_roads = {p.borough: p for p in roads}

    def matches(self, term: PlaceSearch) -> list[PublicArea]:
        hits = search(term)
        if not self.pending_roads:
            return hits
        # A cross street often arrives as the answer to “which stretch?”. Only
        # offer an additional candidate at a verified shared at-grade node.
        from backend.app.ai.streets import search_streets

        crossings = []
        for hit in hits:
            prior = self.pending_roads.get(hit.borough)
            if hit.kind == "street" and prior and hit.name != prior.name:
                crossings.extend(search_streets(f"{prior.name} & {hit.name}", hit.borough))
        return [*crossings, *hits]

    async def lookup(self, terms: list[PlaceSearch], meter: Meter) -> bool:
        """Return progress, not a success claim. Keep all free text out of traces."""
        x = meter.trace
        changed = False
        for term in terms:
            key = term.name.casefold(), term.borough
            if key in self.searched:
                x.repeated_tools += 1
                continue
            self.searched.add(key)
            start = perf_counter()
            x.tool_calls += 1
            event = {
                "tool": "search_places",
                "tool_id": f"{x.run_id}:T{x.tool_calls}",
                "batch": x.model_calls,
                "offset_ms": meter.elapsed(),
                "status": "interrupted",
                "dimensions": [],
                "inputs": ["public_geography"],
            }
            x.timeline.append(event)
            try:
                hits = await asyncio.to_thread(self.matches, term)
                if all(p.note.startswith("Partial name") for p in hits):
                    # Keep known alternatives if the service is down or disagrees with
                    # local boundaries. Never use an address to repair a failed lookup.
                    hits = await fallback(term.name, term.borough, event) or hits
                # Bound a page of candidate metadata, not the number of searches.
                ids = [self.add(p) for p in hits[:12]]
                changed |= ids not in self.results
                self.results.append(ids)
                event.update(
                    rows=len(ids),
                    status="complete" if hits else "unavailable",
                    dimensions=sorted({p.kind for p in hits[:12]}),
                )
            finally:
                event["tool_ms"] = milliseconds(start)
        return changed

    def resolve(self, keys: list[str]) -> list[PublicArea]:
        if not keys or not all(k in self.candidates for k in keys):
            return []
        return [self.candidates[k] for k in dict.fromkeys(keys)]


def location_edit(message: str) -> bool:
    """A short elliptical edit, only used alongside a new public-place search."""
    return bool(
        re.fullmatch(
            r"(?:那(?:么)?|换成|改成|换到|what about |how about |and |switch to |"
            r"same (?:for|near) )[^，,。;；!?？]+[?？。!]*",
            message.strip(),
            re.I,
        )
    )
