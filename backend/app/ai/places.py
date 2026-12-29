"""Offline public reference points, not a geocoder or a filter on 311 coordinates."""

import hashlib
import json
import re
import unicodedata
from dataclasses import dataclass
from functools import cache
from pathlib import Path

from backend.app.ai.geography import extract
from backend.app.schemas.geography import BOROUGHS, DISTRICTS


@dataclass(frozen=True)
class Landmark:
    name: str
    lat: float
    lon: float
    borough: str
    district: int | None
    note: str
    nearby: tuple[int, ...] = ()


def _home_names(team: str, translations: tuple[str, ...]) -> tuple[str, ...]:
    """Require a venue reference; a team name alone need not be a place."""
    return (
        *(f"{team} {suffix}" for suffix in ("home stadium", "home field", "ballpark", "stadium")),
        f"home of the {team}",
        f"home of the New York {team}",
        *(
            f"{name}{qualifier}{suffix}"
            for name in (*translations, team)
            for qualifier in ("", "队", "的", "队的")
            for suffix in ("主场", "体育场", "球场", "棒球场")
        ),
    )


# An institution name is a search term for every verified campus, not an alias for
# the first campus. Only a qualified name (or a matching borough) narrows the set.
_NYU = ("New York University", "NYU", "纽约大学", "纽大")
_FORDHAM = ("Fordham University", "福特汉姆大学")

# Translations and naming variations supplement, never substitute for, the source index.
ALIASES = {
    "Yankee Stadium": (
        *_home_names("Yankees", ("洋基", "扬基")),
        "洋基体育馆",
        "洋基棒球体育场",
        "Yankee ballpark",
    ),
    "Times Square Plaza": ("Times Square", "Times Sq", "Time Square", "时代广场", "时报广场"),
    "Central Park": ("中央公园", "Central Pk"),
    "Central Park Zoo": ("中央公园动物园",),
    "Prospect Park": ("展望公园", "普罗斯佩克特公园"),
    "Flushing Meadows Corona Park": ("Flushing Meadows", "法拉盛草原可乐娜公园", "法拉盛草原公园"),
    "Van Cortlandt Park": ("范科特兰公园",),
    "Statue of Liberty National Monument": ("Statue of Liberty", "自由女神像", "自由女神"),
    "Riverside Park": ("河滨公园",),
    "Washington Square Park": ("华盛顿广场公园",),
    "Bryant Park": ("布莱恩特公园", "布莱恩公园"),
    "Brooklyn Bridge Park": ("布鲁克林大桥公园",),
    "Citi Field": (*_home_names("Mets", ("大都会",)), "花旗球场", "花旗体育场"),
    "Madison Square Garden": ("麦迪逊广场花园", "麦迪逊广场花园球馆"),
    "Barclays Center": ("巴克莱中心",),
    "Arthur Ashe Stadium": ("阿瑟阿什球场", "阿瑟·阿什球场"),
    "Empire State Building": ("帝国大厦",),
    "Lincoln Center": ("林肯中心",),
    "Rockefeller Center": ("洛克菲勒中心",),
    "Columbus Circle Plaza": ("Columbus Circle", "哥伦布圆环"),
    "Union Square Plaza": ("Union Square", "联合广场"),
    "Bronx Zoo": ("布朗克斯动物园",),
    "New York Aquarium": ("纽约水族馆",),
    "American Museum Of Natural History": ("美国自然历史博物馆", "美国自然史博物馆", "AMNH"),
    "Metropolitan Museum Of Art": ("大都会艺术博物馆", "大都会博物馆", "Metropolitan Museum"),
    "Museum Of Modern Art (Moma)": ("MoMA", "Museum of Modern Art", "现代艺术博物馆"),
    "Solomon R Guggenheim Museum": ("Guggenheim Museum", "古根海姆博物馆"),
    "Whitney Museum Of American Art": ("Whitney Museum", "惠特尼博物馆"),
    "Brooklyn Museum Of Art": ("Brooklyn Museum", "布鲁克林博物馆"),
    "Queens Museum": ("皇后区博物馆",),
    "Columbia University": ("哥伦比亚大学", "哥大"),
    "Nyu Main Campus Bldg": (
        *_NYU,
        "New York University main campus",
        "NYU Washington Square",
        "New York University Washington Square",
        "纽约大学主校区",
        "纽大主校区",
    ),
    "Nyu Tandon School Of Engineering": (
        *_NYU,
        "NYU Tandon",
        "New York University Tandon",
        "纽约大学坦登工程学院",
        "纽约大学坦登",
        "纽大坦登",
    ),
    "Fordham University Rose Hill Campus": (
        *_FORDHAM,
        "Fordham University Rose Hill",
        "Fordham Rose Hill",
    ),
    "Fordham University Lincoln Center Campus": (
        *_FORDHAM,
        "Fordham University Lincoln Center",
        "Fordham Lincoln Center",
    ),
    "Queens College": ("皇后学院",),
    "Grand Central Terminal": (
        "Grand Central",
        "Grand Central station",
        "大中央车站",
        "中央火车站",
        "中央车站",
    ),
    "Penn Station": ("Pennsylvania Station", "宾夕法尼亚车站", "宾州车站", "宾州火车站"),
    "Flushing-Main St": ("法拉盛缅街站", "法拉盛地铁站", "Flushing Main Street station"),
    "161 St-Yankee Stadium": ("Yankee Stadium station", "洋基体育场站", "洋基体育场地铁站"),
    "Times Sq-42 St/Port Authority Bus Terminal": (
        "Times Square station",
        "Times Square 42nd St station",
        "时代广场地铁站",
        "时代广场站",
    ),
}


def _normalize(text: str) -> str:
    key = unicodedata.normalize("NFKC", text).casefold()
    key = key.translate(
        str.maketrans(
            "體場園時報廣隊動紐約車學藝術館魯倫亞麥聯會揚",
            "体场园时报广队动纽约车学艺术馆鲁伦亚麦联会扬",
        )
    )
    key = re.sub(
        r"\b(university|college|hospital|institute|museum|airport|park)[’']s\b", r"\1", key
    )
    key = re.sub(r"[.’']", "", key)
    key = re.sub(r"[\W_]+", " ", key).strip()
    key = re.sub(r"(?<=\d)(?:st|nd|rd|th)\b", "", key)
    key = re.sub(r"\bstreet\b", "st", key)
    key = re.sub(r"\b(?:ave|avenue)\b", "av", key)
    key = re.sub(r"\bsquare\b", "sq", key)
    return re.sub(r"\bsubway station\b", "station", key)


@cache
def _index() -> tuple[re.Pattern[str], dict[str, set[Landmark]]]:
    aliases: dict[str, set[Landmark]] = {}
    path = Path(__file__).with_name("public_landmarks.json")
    points = path.read_bytes()
    side_data = json.loads(path.with_name("public_sides.json").read_bytes())
    sides = (
        side_data["sides"]
        if hashlib.sha256(points).hexdigest() == side_data["index_sha256"]
        else {}
    )
    for source, name, lat, lon, code in json.loads(points):
        district = code if code in DISTRICTS and source != "dot:multiple" else None
        note = (
            "Reported district is broader than immediate surroundings; not a radius."
            if district
            else "Multi-district plaza. Use broader borough context, not vicinity."
            if source == "dot:multiple"
            else "Special area, not a regular district. Use broader borough, not adjacent CDs."
        )
        nearby = tuple(sides.get(f"{source}:{name}", ()))
        if nearby:
            note = (
                "Special area. Nearby regular districts ordered by distance to boundary: "
                + ", ".join(str(cd % 100) for cd in nearby)
                + ". "
                "None contains this landmark. For relocation, compare nearby districts as "
                "separate side contexts (one query per district), or broader borough context. "
                "Weather uses the landmark itself."
            )
        # A stop may bear a street, neighborhood or landmark name. Bare street names
        # do not mean the station. A purpose-built station alias may be more specific.
        label = name.replace("'S", "'s").replace(" Of ", " of ").replace("Nyu ", "NYU ")
        if source.startswith("mta:") and not name.endswith("Station"):
            label += " station"
        elif name == "Times Square Plaza":
            label = "Times Square"
        elif name == "Nyu Main Campus Bldg":
            label = "NYU main campus"
        landmark = Landmark(label, lat, lon, BOROUGHS[code // 100 - 1], district, note, nearby)
        for alias in (label, *ALIASES.get(name, ())):
            aliases.setdefault(_normalize(alias), set()).add(landmark)
    # Longest at each position wins (e.g. Central Park Zoo, not Central Park).
    pattern = "|".join(map(re.escape, sorted(aliases, key=len, reverse=True)))
    return re.compile(
        r"(?:(?<![a-z0-9])|(?=[\u3400-\u9fff]))(?:" + pattern + r")(?![a-z0-9])"
    ), aliases


def catalogue_search(name: str, borough: str | None = None) -> list[Landmark]:
    """Name lookup, including ambiguous station names and distinct campuses.

    Unlike mention detection, never match a shorter name *inside* the search term.
    """
    _, aliases = _index()
    key = _normalize(name)
    matches = aliases.get(key, set())
    if not matches and len(key) >= 4:
        # Return qualified catalogue entries for the planner to inspect, not to
        # silently select (an institution can have several different campuses).
        matches = {p for k, items in aliases.items() if k.startswith(key + " ") for p in items}
    return sorted(
        (p for p in matches if not borough or p.borough == borough),
        key=lambda p: (p.name, p.borough, p.district or 0),
    )


def bare_place_followup(message: str) -> bool:
    """A place-only edit retains the prior analytic task, not the prior geography."""
    pattern, _ = _index()
    remainder, n = pattern.subn("@", _normalize(message))
    return n == 1 and bool(
        re.fullmatch(
            r"(?:那|那么|换成|what about |how about |and )?\s*"
            r"(?:纽约|new york )?@\s*(?:附近|周边)?呢?",
            remainder,
        )
    )


def find_places(question: str) -> list[Landmark]:
    """Return verified mentions in order, never pick one of several plausible anchors."""
    from backend.app.ai.discovery import longer_name

    pattern, aliases = _index()
    text = _normalize(question)
    found = []
    for match in pattern.finditer(text):
        if longer_name(match[0], text[match.end() :]):
            # Let the planner look up the whole name rather than using the
            # location of the parent institution for a different site.
            continue
        candidates = aliases[match[0]]
        if len(candidates) > 1:
            boroughs = extract(question).parents
            candidates = {p for p in candidates if p.borough in boroughs}
            if len(candidates) != 1:
                return []
        place = next(iter(candidates))
        if re.search(r"university|college|campus", place.name, re.I) and re.match(
            r"\s*的?\s*(?:[a-z]+\s*){1,4}(?:工学院|学院|校区|分校|附属医院)",
            text[match.end() :],
        ):
            # A mixed-language school or branch qualifier can change boroughs.
            # Leave the full name for the same English-normalization/search workflow.
            continue
        if re.match(r" (?:university )?campus\b|校区", text[match.end() :]) and not re.search(
            r"university|college|school|campus", place.name, re.I
        ):
            # A campus named after another place is not that landmark.
            continue
        if place.name == "Central Park" and re.match(
            r" (?:west|south|north|east)\b|[东西南北](?:街|路|大道)", text[match.end() :]
        ):
            # Streets around the park are not the park's special area.
            continue
        if place not in found:
            found.append(place)
    return found
