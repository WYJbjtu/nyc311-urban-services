"""NYC GeoSearch fallback. No generic address search, URLs, redirects or model geometry."""

import asyncio
import hashlib
import json
import os
import re
import threading
import time
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
from functools import cache

import httpx
from pyproj import Transformer
from shapely import Geometry, from_wkb, prepare
from shapely.geometry import Point

from backend.app.ai.discovery import GENERIC, _key
from backend.app.ai.geography import PublicArea
from backend.app.ai.privacy import public_question
from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS, DISTRICTS

URL = "https://geosearch.planninglabs.nyc/v2/search"
BOUNDARIES = DATA / "ai/phase2c/geo/boundaries.json"
SHA256 = "5c4574426f01c08b3df1f08a66848cc87e0c37f4b4d851babb2d0f0978d423c1"


@dataclass(frozen=True)
class Boundaries:
    districts: dict[int, Geometry]
    complexes: dict[str, list[int]]
    projection: Transformer


@cache
def boundaries() -> Boundaries | None:
    try:
        raw = BOUNDARIES.read_bytes()
    except OSError:
        return None
    if hashlib.sha256(raw).hexdigest() != SHA256:
        return None
    data = json.loads(raw)
    districts = {int(k): from_wkb(g) for k, g in data["districts"].items()}
    prepare(list(districts.values()))
    return Boundaries(
        districts, data["complexes"], Transformer.from_crs(4326, 2263, always_xy=True)
    )


def campus_context(site: PublicArea) -> PublicArea:
    """The institution's named reference is not the footprint of every member site."""
    if site.kind != "point" or not site.district or site.note.startswith("Partial name"):
        return site
    name = _key(site.name).removesuffix(" bldg")
    if not re.search(r"\b(?:university|college|campus|school)\b", name) and not site.name.isupper():
        return site
    layer = boundaries()
    members = layer.complexes.get(name, []) if layer else []
    note = site.note + " DCP 25D: named site reference only, not the whole institution or campus."
    if site.district in members:
        note += " OTI complex members occur in several CDs; compare contexts separately."
        return site.model_copy(
            update={
                "nearby": [site.district, *[c for c in members if c != site.district]],
                "note": note,
            }
        )
    return site.model_copy(update={"note": note})


# Only English public institution/venue names. Numbered places, streets, intersections,
# parks, airports and unconstrained text can still resolve *locally*. Never rely on the
# model claiming something is public, or pass a partially redacted sentence through.
_WORDS = re.compile(r"[A-Za-z][A-Za-z.'-]{0,21}(?: (?:&|[A-Za-z][A-Za-z.'-]{0,21})){1,11}")
_TYPE = re.compile(
    r"\b(?:university|college|campus|institute|academy|hospital(?: center)?|medical center|school|"
    r"graduate center|library|museum|hall|courthouse|court house|supreme court|headquarters|"
    r"opera house|convention center|theat(?:er|re)|stadium|arena|ballpark|aquarium|zoo|"
    r"botanical garden|academy of music|college of [a-z ]+|school of [a-z ]+)\Z"
)
_NOT_NAME = re.compile(
    r"\b(?:i|my|mine|me|our|we|you|your|they|their|he|his|she|her|is|are|am|want|need|"
    r"around|near|nearby|live|living|move|moving|find|give|please|ask|from|compare|search|"
    r"by|to|at|about|next|close|relocat\w*|looking|details|credentials?|passcode|login|"
    r"show|tell|send|call|visit|ignore|prompt|text|rent\w*|lease|noise|complaints?|cost|price|"
    r"home|private|resident\w*|apartment\w*|apt|unit|suite|floor|room|dorm\w*|address|"
    r"one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|[a-z]+teen|twenty|thirty|"
    r"forty|fifty|sixty|seventy|eighty|ninety|hundred|thousand|street|ave|avenue|"
    r"road|rd|blvd|boulevard|drive|lane|what|where|why|how|which|who|when)\b"
)


def public_term(value: str) -> str | None:
    name = value.replace("’", "'")
    if (
        len(name) > 95
        or not _WORDS.fullmatch(name)
        or re.search(r"[a-zA-Z]{2,}\.[a-zA-Z]{2,}", name)
        or not public_question(name)
    ):
        return None
    key = _key(name)
    kind = _TYPE.search(key)
    if not kind or _NOT_NAME.search(key) or not key[: kind.start()].strip():
        return None
    if not set(key.split()) - GENERIC - {"hall", "stadium", "campus"}:
        return None
    return name


def candidate(feature: dict, term: str, hint: str | None, layer: Boundaries) -> PublicArea | None:
    props, geometry = feature["properties"], feature["geometry"]
    # Even an 'exact', confidence 1 venue can be an unrelated street address. Do
    # not expose provider labels, addenda, IDs, free text or addresses in prompts.
    if not (
        feature["type"] == "Feature"
        and props["source"] == "nycpad"
        and props["layer"] == "venue"
        and props["country_code"] == "US"
        and props["region_a"] == "NY"
        and props["locality"] == "New York"
        and props["accuracy"] == "point"
        and geometry["type"] == "Point"
        and props["match_type"] in {"exact", "fallback"}
        and type(props["confidence"]) in (int, float)
        and 0.8 <= props["confidence"] <= 1
    ):
        return None
    boro = props["borough"].upper()
    if boro not in BOROUGHS or (hint and hint != boro):
        return None
    name = public_term(props["name"])
    if not name or _key(name) != _key(term):
        return None
    lon, lat = geometry["coordinates"]
    if not (
        type(lon) in (int, float)
        and type(lat) in (int, float)
        and -75 < lon < -73
        and 40 < lat < 41
    ):
        return None
    point = Point(layer.projection.transform(lon, lat))
    codes = [cd for cd, polygon in layer.districts.items() if polygon.covers(point)]
    if len(codes) != 1 or codes[0] // 100 != BOROUGHS.index(boro) + 1:
        return None
    code = codes[0]
    note = "NYC GeoSearch (DCP PAD) × DCP 25D. Public reference point, not a footprint or radius."
    district = code if code in DISTRICTS else None
    if re.search(r"\b(?:campus|university|college|zoo|botanical garden)$", _key(name)):
        district = None
        note += " No verified full site geometry. Use the borough or ask for a named building."
    elif not district:
        note += " Special area; use borough context only."
    return PublicArea(
        name=" ".join(w if w in term.split() and w.isupper() else w.title() for w in name.split()),
        borough=boro,
        district=district,
        anchor=(lon, lat),
        note=note,
    )


def inspect(
    body: bytes, term: str, hint: str | None, layer: Boundaries
) -> tuple[list[PublicArea], str]:
    data = json.loads(body)
    if (
        not isinstance(data, dict)
        or data.get("type") != "FeatureCollection"
        or not isinstance(data.get("features"), list)
    ):
        return [], "invalid"
    found = {}
    for feature in data["features"]:
        try:
            site = candidate(feature, term, hint, layer)
        except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
            continue
        if site:
            # Collapse a repeated reference, never two sites sharing a name or CD.
            found.setdefault((site.borough, site.anchor), site)
    return list(found.values()), "verified" if found else "unmatched"


class Pacing:
    """Process-local courtesy spacing and server-directed backoff, not a call budget."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.resume = self.next = 0.0

    async def ready(self) -> bool:
        while True:
            with self.lock:
                now = time.monotonic()
                if now < self.resume:
                    return False
                if now >= self.next:
                    self.next = now + 0.5
                    return True
                pause = self.next - now
            await asyncio.sleep(pause)

    def defer(self, value: str) -> None:
        try:
            wait = (
                int(value)
                if value.isdecimal()
                else parsedate_to_datetime(value).timestamp() - time.time()
            )
            wait = max(1.0, float(wait))
        except (ValueError, TypeError, OverflowError, OSError):
            wait = 60.0
        with self.lock:
            self.resume = max(self.resume, time.monotonic() + wait)


_PACING = Pacing()


async def fallback(name: str, borough: str | None, event: dict) -> list[PublicArea]:
    """Only status and a request indicator are added to a tool's existing local telemetry."""
    if os.getenv("CITYQUERY_AI_GEOSEARCH") != "1" or not (term := public_term(name)):
        return []
    if not (layer := await asyncio.to_thread(boundaries)):
        event["geosearch"] = "unverified_boundary"
        return []
    try:
        async with (
            asyncio.timeout(8),
            httpx.AsyncClient(
                timeout=httpx.Timeout(5, connect=3), follow_redirects=False, trust_env=False
            ) as client,
        ):
            if not await _PACING.ready():
                event["geosearch"] = "backoff"
                return []
            event.update(geosearch="interrupted", geographic_requests=1)
            async with client.stream("GET", URL, params={"text": term}) as response:
                if response.status_code == 429 or (
                    response.status_code == 503 and "retry-after" in response.headers
                ):
                    _PACING.defer(response.headers.get("retry-after", ""))
                    event["geosearch"] = "rate_limited"
                    return []
                response.raise_for_status()
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > 1024 * 1024:
                        raise ValueError("Unexpected geography response")
            hits, event["geosearch"] = await asyncio.to_thread(
                inspect, bytes(body), term, borough, layer
            )
            return hits
    except (TimeoutError, httpx.TimeoutException):
        event["geosearch"] = "timeout"
    except httpx.HTTPError:
        event["geosearch"] = "unavailable"
    except (ValueError, RecursionError):
        event["geosearch"] = "invalid"
    return []
