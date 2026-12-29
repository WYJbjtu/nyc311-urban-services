"""Search verified NYC public names offline. No user-supplied text leaves this process."""

import hashlib
import json
import re
import unicodedata
from collections import defaultdict
from functools import cache

from backend.app.ai.geography import PublicArea
from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS

DIRECTORY = DATA / "ai/refinement/discovery/directory.json"
REVIEWED = "5cec54e285c283704e015d4939939c37b6af99daf0e670ca08b764e2552dd48d"
EXPAND = {
    "mt": "mount",
    "saint": "st",
    "univ": "university",
    "hosp": "hospital",
    "ctr": "center",
    "cntr": "center",
    "intl": "international",
    "coll": "college",
    "med": "medical",
    "comm": "community",
    "inst": "institute",
    "sch": "school",
}
GENERIC = frozenset(
    "new york city ny nyc the of and for public campus university college school medical center "
    "hospital library museum park airport brooklyn queens bronx manhattan island staten".split()
)


def _key(name: str) -> str:
    text = unicodedata.normalize("NFKD", name).casefold().replace("&", " and ")
    text = re.sub(r"[’'.\u0300-\u036f]", "", text)
    # e.g. PS1 and PS 1. Keep complete tokens rather than substring matching.
    tokens = re.findall(r"[^\W_\d]+|\d+", text)
    return " ".join(EXPAND.get(t, t) for t in tokens).removeprefix("the ")


def _variants(key: str) -> set[str]:
    names = {key.removeprefix("cuny "), key.removesuffix(" campus")}
    if key.startswith("cuny "):
        names.add(key.removeprefix("cuny ") + " of new york")
    if key.endswith(" hospital center"):
        names.add(key.removesuffix(" center"))
    if key.endswith(" airport"):
        names.add(key.replace(" international ", " "))
    if key.endswith(" campus") and " university " in key:
        institution, _, site = key.partition(" university ")
        names.update(
            {institution + " university", institution + " " + site.removesuffix(" campus")}
        )
    return names - {key, ""}


type Index = dict[str, list[PublicArea]]


@cache
def _index() -> tuple[Index, Index]:
    # No automatic downloads or provider fallback, including on missing or changed data.
    try:
        raw = DIRECTORY.read_bytes()
    except OSError:
        return {}, {}
    if hashlib.sha256(raw).hexdigest() != REVIEWED:
        return {}, {}
    names: Index = defaultdict(list)
    variants: Index = defaultdict(list)
    for row in json.loads(raw):
        aliases = row.pop("aliases")
        row.pop("reference")  # build provenance only
        place = PublicArea(**row)
        for name in (place.name, *aliases):
            key = _key(name)
            names[key].append(place)
            for variant in _variants(key):
                variants[variant].append(place)
    return names, variants


def _distinct(places: list[PublicArea], borough: str | None) -> list[PublicArea]:
    results = {}
    for place in places:
        if borough and borough != place.borough:
            continue
        # The same site can occur in both OTI and FacDB. The directory orders the
        # original OTI anchors and special-district geometries before alternatives.
        key = (_key(place.name), place.kind, place.borough, place.district)
        results.setdefault(key, place)
    # Parks can have multiple management parcels. A parcel in only one CD does
    # not narrow a same-name, same-borough feature already spanning that CD and others.
    covered = {
        (_key(p.name), p.borough, code)
        for p in results.values()
        if p.kind == "area" and len(p.nearby) > 1
        for code in p.nearby
    }
    return [
        p.model_copy(deep=True)
        for p in results.values()
        if p.kind != "area" or (_key(p.name), p.borough, p.district) not in covered
    ]


def longer_name(mention: str, remainder: str) -> bool:
    """Does the next word qualify a shorter catalogue hit (e.g. a branch)?"""
    word = re.match(r" +([a-z0-9]+)", remainder)
    if not word or word[1] in {
        "and",
        "at",
        "in",
        "for",
        "on",
        "near",
        "or",
        "the",
        "vs",
        "versus",
        "compared",
    }:
        return False
    # A named branch may be absent locally. Do not anchor a medical center or
    # other campus to the known parent simply because that site's name is new.
    if re.search(
        r"\b(?:college|university|hospital|institute|nyu|cuny)$", _key(mention)
    ) and re.match(
        r" (?:[a-z]+ ){1,4}(?:campus|hospital|medical center|library|school|stadium|college)\b",
        remainder,
    ):
        return True
    prefix = _key(mention + " " + word[1])
    names, _ = _index()
    return prefix in names or any(k.startswith(prefix + " ") for k in names)


def search_public(name: str, borough: str | None = None) -> list[PublicArea]:
    """Offer candidate identities, not a borough guess, address lookup or statistical filter."""
    if borough:
        borough = borough.upper()
        if borough not in BOROUGHS:
            return []
    name = re.sub(r",\s*(?:NYC|New York City|NY)\s*$", "", name, flags=re.I)
    base, sep, suffix = name.rpartition(",")
    if sep and (explicit := suffix.strip().upper()) in BOROUGHS:
        if borough and explicit != borough:
            return []
        name, borough = base, explicit
    key = _key(name)
    if (
        not key
        or key.upper() in BOROUGHS
        or key
        in {"nyc", "new york", "new york city", "ferry terminal", "airport", "hospital", "park"}
    ):
        return []
    names, variants = _index()
    for index in names, variants:
        if exact := _distinct(index.get(key, []), borough):
            return exact
    # Some official names join words that are commonly written separately.
    compact = key.replace(" ", "")
    if len(compact) > 5:
        alt = [
            p for label, group in names.items() if label.replace(" ", "") == compact for p in group
        ]
        if exact := _distinct(alt, borough):
            return exact
    # Partial discovery keeps every supplied term. A generic facility type, an unknown
    # campus qualifier or an out-of-city suffix must not collapse to a famous NYC site.
    terms = set(key.split())
    if len(terms) < 2:
        return []
    if terms - GENERIC:
        matches = [
            p for label, group in names.items() if terms <= set(label.split()) for p in group
        ]
    else:
        # A multi-site institution may consist entirely of common words. In that
        # case require a long *contiguous* name, not just e.g. 'Queens hospital'.
        matches = [
            p
            for label, group in names.items()
            if len(terms) >= 4 and label.startswith(key + " ")
            for p in group
        ]
    choices = _distinct(matches, borough)
    for place in choices:
        place.note = "Partial name; verify intended site. " + place.note
    return sorted(choices, key=lambda p: len(p.name))
