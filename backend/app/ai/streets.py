"""Offline, name-only lookup of public NYC roadbeds and shared at-grade nodes."""

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from dataclasses import dataclass, field
from functools import cache
from pathlib import Path

from pyproj import Geod

from backend.app.ai.geography import PublicArea
from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS, DISTRICTS

INDEX = DATA / "ai/refinement/streets/index.json"
_INDEX_DIGEST = "0c4f23b13f72bc4b5e2f29e98a1df20e9ccd45c62df4923168463d312f673603"
_GEOD = Geod(ellps="WGS84")

_SUFFIXES = {
    "STREET": "ST",
    "AVENUE": "AVE",
    "BOULEVARD": "BLVD",
    "ROAD": "RD",
    "PLACE": "PL",
    "DRIVE": "DR",
    "COURT": "CT",
    "LANE": "LN",
    "TERRACE": "TER",
    "PARKWAY": "PKWY",
    "EXPRESSWAY": "EXPY",
    "HIGHWAY": "HWY",
    "TURNPIKE": "TPKE",
    "CONCOURSE": "CONC",
    "CIRCLE": "CIR",
    "BRIDGE": "BRG",
    "TUNNEL": "TUNL",
    "SQUARE": "SQ",
    "PLAZA": "PLZ",
}
_DIRECTIONS = {s: s[0] for s in ("NORTH", "SOUTH", "EAST", "WEST")}
_WORDS = {**_SUFFIXES, "AV": "AVE", "SAINT": "ST"}
_EXPAND = {v: k.title() for k, v in _SUFFIXES.items()}
_CARDINALS = {v: k.title() for k, v in _DIRECTIONS.items()}
_ORDINAL = {
    word: str(i)
    for i, word in enumerate(
        "FIRST SECOND THIRD FOURTH FIFTH SIXTH SEVENTH EIGHTH NINTH TENTH ELEVENTH TWELFTH".split(),
        1,
    )
}
_JOIN = re.compile(r"\s*(?:&|/|\b(?:AND|AT)\b|与|和|交叉)\s*")

type Coord = tuple[float, float]


@dataclass
class _Road:
    label: str
    borough: str
    codes: list[int]
    anchor: Coord
    nodes: list[tuple[list[int], list[int], Coord]] = field(default_factory=list)


def _key(name: str) -> str:
    text = re.sub(r"[.'’]", "", name)
    text = re.sub(r"\b(\d+)(?:ST|ND|RD|TH)\b", r"\1", text)
    words = [_ORDINAL.get(w, _WORDS.get(w, w)) for w in text.split()]
    # Lettered roads (e.g. Avenue N) and North Street are not directional modifiers.
    if len(words) > 2 or not any(w in _EXPAND for w in words):
        words = [_DIRECTIONS.get(w, w) for w in words]
    return " ".join(words)


def _display(name: str) -> str:
    words = name.title().split()
    for i, word in enumerate(name.split()):
        if word.isdigit():
            n = int(word)
            ending = "th" if 10 <= n % 100 < 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
            words[i] = word + ending
        elif word == "ST" and (i == 0 or name.startswith("AVE ST ")):
            words[i] = "St."
        elif word in _EXPAND:
            words[i] = _EXPAND[word]
        elif word in _CARDINALS and (len(words) > 2 or not any(w in _EXPAND for w in name.split())):
            words[i] = _CARDINALS[word]
        elif word in {"OF", "THE"}:
            words[i] = word.lower()
    return " ".join(words)


@cache
def _load(path: Path) -> dict[str, dict[int, _Road]]:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != _INDEX_DIGEST:
        raise ValueError("Unverified street catalogue")
    rows, nodes = json.loads(data)
    roads = [_Road(_display(n), BOROUGHS[b - 1], cds, tuple(p)) for n, b, cds, p in rows]
    lookup: dict[str, dict[int, _Road]] = defaultdict(dict)
    by_boro = {(_key(row[0]), row[1]) for row in rows}
    for i, row in enumerate(rows):
        key = _key(row[0])
        lookup[key][i] = roads[i]
        if key[:2] in {"N ", "S ", "E ", "W "} and " " in key[2:]:
            # Return named East/West and North/South halves as separate candidates.
            opposite = {"N": "S", "S": "N", "E": "W", "W": "E"}[key[0]] + key[1:]
            if ((opposite, row[1]) in by_boro and (key[2:], row[1]) not in by_boro) or re.fullmatch(
                r"\d+ (?:ST|AVE)", key[2:]
            ):
                lookup[key[2:]][i] = roads[i]
    for refs, codes, coord in nodes:
        for i in refs:
            roads[i].nodes.append((refs, codes, tuple(coord)))
    return dict(lookup)


def _area(
    name: str, borough: str, codes: list[int], anchor: Coord, kind: str, divided: bool = False
) -> PublicArea:
    regular = sorted(cd for cd in codes if cd in DISTRICTS)
    district = regular[0] if len(codes) == len(regular) == 1 else None
    note = "NYC OTI CSCL × DCP 25D. " + (
        "Same-name roadbeds in this borough may be disconnected; weather anchor is illustrative. "
        if kind == "street"
        else "Shared at-grade roadbed endpoint. "
    )
    if divided:
        note += "Multiple nearby roadbed nodes; the weather anchor is one of them. "
    if not district:
        if kind == "intersection" and len(codes) > 1:
            note += "Boundary context includes sides within 1 m of a junction node. "
        note += "No single regular CD. "
        if regular:
            note += "Use listed districts as separate contexts. "
    if len(regular) < len(codes):
        note += "Includes special-area context. "
    return PublicArea(
        name=name,
        borough=borough,
        kind=kind,
        district=district,
        nearby=[] if district else regular,
        anchor=anchor,
        note=note + "Whole districts only, not street-level statistics.",
    )


def search_streets(name: str, borough: str | None = None) -> list[PublicArea]:
    """Return alternatives, not an inferred borough or a coordinate for an arbitrary crossing."""
    name = unicodedata.normalize("NFKC", name).upper().strip()
    if not name or len(name) > 180:
        return []
    if "," in name:
        name, suffix = (s.strip() for s in name.rsplit(",", 1))
        if suffix not in BOROUGHS or (borough and borough.upper() != suffix):
            return []
        borough = suffix
    name = re.sub(
        r"^(?:INTERSECTION|CORNER) OF\s+|\s+(?:INTERSECTION|JUNCTION)$|交叉口$|路口$", "", name
    )
    parts = [_key(part) for part in _JOIN.split(name)]
    if len(parts) not in (1, 2) or len(set(parts)) != len(parts):
        return []
    try:
        lookup = _load(INDEX)
    except (OSError, ValueError):
        return []
    left = lookup.get(parts[0], {})
    right = lookup.get(parts[-1], {})
    result = []
    crossings: dict[tuple[str, str], list[tuple[Coord, list[int]]]] = defaultdict(list)
    seen: set[Coord] = set()
    for i, road in left.items():
        if borough and road.borough != borough.upper():
            continue
        if len(parts) == 1:
            result.append(_area(road.label, road.borough, road.codes, road.anchor, "street"))
            continue
        for refs, codes, coord in road.nodes:
            other = next((right[j] for j in refs if j != i and j in right), None)
            if other and coord not in seen:
                label = f"{road.label} & {other.label}"
                crossings[label, road.borough].append((coord, codes))
                seen.add(coord)
    for (label, boro), nodes in crossings.items():
        # Divided roadbeds may have several at-grade nodes at the same junction.
        # Keep distant crossings of the same two streets as distinct alternatives.
        while nodes:
            point, codes = nodes.pop(0)
            close = [(p, cds) for p, cds in nodes if _GEOD.inv(*point, *p)[2] <= 50]
            for node in close:
                nodes.remove(node)
            sides = sorted(set(codes).union(*(cds for p, cds in close)))
            result.append(_area(label, boro, sides, point, "intersection", bool(close)))
    return result
