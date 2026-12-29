"""Bounded place mentions, separate from registry lookup and intent validation."""

import re
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING

from pydantic import Field

from backend.app.ai.contracts import Area, Place
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.query import Parameters

if TYPE_CHECKING:
    from backend.app.ai.places import Landmark

ALIASES = {
    "MANHATTAN": ("Manhattan", "MN", "曼哈顿", "曼哈坦", "曼哈頓"),
    "BRONX": ("Bronx", "BX", "布朗克斯", "布朗士", "布朗克士", "布朗克斯区"),
    "BROOKLYN": ("Brooklyn", "BK", "Kings County", "布鲁克林", "布魯克林", "布碌仑"),
    "QUEENS": ("Queens", "QN", "皇后区", "皇后", "昆斯"),
    "STATEN ISLAND": ("Staten Island", "SI", "史泰登岛", "斯塔滕岛", "史坦顿岛"),
}
NAMES = {alias.upper(): parent for parent, aliases in ALIASES.items() for alias in aliases}
PARENT = re.compile(
    r"(?<![A-Z])(?:"
    + "|".join(map(re.escape, sorted(NAMES, key=len, reverse=True)))
    + r")(?![A-Z])"
)
CITY = re.compile(
    r"(?<![A-Z])(?:ALL NYC|NYC|NEW YORK CITY|CITYWIDE|CITY-WIDE)(?![A-Z])|全市|纽约市"
)
WORDS = {
    word: i
    for i, word in enumerate(
        "one two three four five six seven eight nine ten eleven twelve thirteen fourteen "
        "fifteen sixteen seventeen eighteen nineteen twenty".split(),
        1,
    )
}
SPELLED = re.compile(r"\b(DISTRICT|BOARD|CB|CD) (" + "|".join(WORDS).upper() + r")\b")
NUMBERS = {char: i for i, char in enumerate("一二三四五六七八九十", 1)}
NUMBERS.update({"十" + k: 10 + v for k, v in NUMBERS.items() if v < 10})
BOARD = re.compile(
    r"(?<![A-Z])(?:COMMUNITY\s*)?(?:DISTRICT|BOARD|CD|CB)\s*(?:NO\.?\s*|[#:-]\s*)?"
    r"(\d{1,3})(?!\d)|第\s*([一二三四五六七八九十\d]+)\s*(?:社区区?|区)|"
    r"(?:社区区号?|社区委员会)\s*([一二三四五六七八九十\d]+)号?|"
    r"(\d{1,2})(?:ST|ND|RD|TH)\s+(?:COMMUNITY\s+)?(?:DISTRICT|BOARD)\b|"
    r"(?<!\d)(\d{1,3})\s*(?:社区区?|区)"
)
CODE = re.compile(r"(?<![\d.-])([1-5]\d{2})(?!\d|[.-]\d)")
PAIR = re.compile(r"\b(?:and|versus|vs\.?|with)\b|和|与|跟", re.I)
ROAD_SUFFIX = re.compile(
    r"(?:ST|ND|RD|TH)?\s+(?:ST(?:REET)?|AVE(?:NUE)?|RD|ROAD|DR(?:IVE)?|PL(?:ACE)?|BLVD)\b"
)


class PublicArea(Parameters):
    name: str
    borough: str
    district: int | None
    note: str
    nearby: list[int] = []
    kind: str = "point"
    anchor: tuple[float, float] = Field(exclude=True)
    transit_stop: str | None = Field(None, exclude=True)

    @property
    def label(self) -> str:
        area = self.borough.title()
        if self.district:
            area += f" Community District {self.district % 100}"
        return f"{self.name} · {area}"


def from_catalogue(p: "Landmark") -> PublicArea:
    # Preserve the reference point for station distances while using a matching
    # DCP area, if present, to identify residential sides of the whole feature.
    from backend.app.ai.discovery import search_public
    from backend.app.ai.places import _normalize

    areas = [
        a
        for a in search_public(p.name, p.borough)
        if a.kind == "area" and _normalize(a.name) == _normalize(p.name)
    ]
    if len(areas) == 1:
        return areas[0].model_copy(update={"anchor": (p.lon, p.lat), "name": p.name})
    return PublicArea(
        name=p.name,
        borough=p.borough,
        district=p.district,
        note=p.note,
        nearby=list(p.nearby),
        anchor=(p.lon, p.lat),
    )


def public_areas(message: str, previous: list[PublicArea]) -> list[PublicArea]:
    from backend.app.ai.geosearch import campus_context
    from backend.app.ai.places import find_places

    hits = find_places(message)
    if hits:
        return [campus_context(from_catalogue(p)) for p in hits]
    if previous and re.search(
        r"这里|那[里儿]|这[儿边]|该地|这一带|当地|^周边|该区|那个地区|刚才的|"
        r"\b(?:there|here|that area|this area|same area|around it)\b|^nearby\b",
        message,
        re.I,
    ):
        return previous
    return []


@dataclass(frozen=True)
class Mentions:
    parents: tuple[str, ...] = ()
    numbers: tuple[int, ...] = ()
    city: bool = False


def canonical_text(text: str) -> str:
    key = " ".join(unicodedata.normalize("NFKC", text).upper().split())
    return SPELLED.sub(lambda m: f"{m[1]} {WORDS[m[2].lower()]}", key)


def extract(text: str) -> Mentions:
    key = canonical_text(text)
    parents = tuple(dict.fromkeys(NAMES[m[0]] for m in PARENT.finditer(key)))
    numbers = []
    for match in BOARD.finditer(key):
        token = next(t for t in match.groups() if t)
        numbers.append(int(token) if token.isdecimal() else NUMBERS.get(token, -1))
    # 311 is also the name of the service. It is a district only with an explicit
    # district designator or as an entire identifier, never in '311 requests'.
    for match in CODE.finditer(key):
        if match[1] == "311" and key != "311":
            continue
        if ROAD_SUFFIX.match(key, match.end()):
            continue  # A numbered road isn't a composite board code.
        if not re.search(r"(?:\bTOP|\bLIMIT|前)\s*$", key[: match.start()]):
            numbers.append(int(match[1]))
    if len(parents) == 1 and not numbers:
        parent = PARENT.search(key)
        short = re.match(r"\s*#?(\d{1,2})(?!\d|[./-]\d|[月日号])", key[parent.end() :])
        if short and ROAD_SUFFIX.match(key, parent.end() + short.end()):
            short = None
        board = re.search(r"(?:^|\bIN |\bFOR )(\d{2}) $", key[: parent.start()])
        if short or board:
            numbers.append(int((short or board)[1]))
    return Mentions(parents, tuple(dict.fromkeys(numbers)), bool(CITY.search(key)))


def candidates(mentions: Mentions, inherited: str | None = None) -> list[Place]:
    """Intersect constraints, never infer an area from a point or invent a code."""
    if not mentions.numbers:
        if mentions.parents:
            return [Place(borough=b) for b in mentions.parents]
        return [Place()] if mentions.city else []
    if len(mentions.parents) > 1:
        return []  # assigning several boards to parents needs explicit clarification
    parent = mentions.parents[0] if mentions.parents else inherited
    return [
        Place(borough=b, district=code)
        for code, (b, _) in DISTRICTS.items()
        if (not parent or b == parent)
        and all(n == (code if n >= 100 else code % 100) for n in mentions.numbers)
    ]


def district_pair(text: str) -> tuple[Place, ...]:
    """Only pair boards explicitly bound on each side of a comparison."""
    pairs = []
    for join in PAIR.finditer(text):
        a = candidates(extract(text[: join.start()]))
        b = candidates(extract(text[join.end() :]))
        if len(a) == len(b) == 1 and a != b:
            pairs.append((a[0], b[0]))
    return pairs[0] if len(pairs) == 1 else ()


def as_area(place: Place) -> Area:
    if place.district:
        return Area(
            name=f"{place.borough.title()} District {place.district % 100}",
            level="reported district",
            identifier=str(place.district),
            parent=place.borough,
        )
    if place.borough:
        return Area(
            name=place.borough.title(), level="borough", identifier=place.borough, parent="NYC"
        )
    return Area(name="New York City", level="city", identifier="NYC")


def resolve_area(name: str) -> list[Area]:
    # Unlike extraction from a question, a resolver argument must be entirely a place.
    # For example, never turn an unknown neighborhood plus ', Brooklyn' into Brooklyn.
    key = canonical_text(name)
    if re.fullmatch(r"\d{1,2}", key):
        key = "DISTRICT " + key
    found = extract(key)
    remainder = PARENT.sub("", CITY.sub("", BOARD.sub("", key)))
    remainder = re.sub(r"\b(?:THE|IN|OF|BOROUGH)\b|[区,，()#]", "", remainder).strip()
    if remainder and not (found.numbers and remainder.isdecimal()):
        return []
    if len(found.parents) > 1 or any(b not in BOROUGHS for b in found.parents):
        return []
    return [as_area(p) for p in candidates(found)]
