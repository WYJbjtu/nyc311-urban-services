"""Public area → possible NTA and ZCTA contexts, not postal or market boundaries."""

import hashlib
import json
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from pyproj import Transformer
from shapely import Geometry, from_wkb, prepare
from shapely.geometry import Point

from backend.app.ai.geography import PublicArea
from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS, DISTRICTS

ROOT = DATA / "ai/rent-geo"
FT_M = 3937 / 1200  # US survey feet per metre, EPSG:2263


@dataclass(frozen=True)
class _Layer:
    data: dict
    polygons: dict[str, Geometry]
    projection: Transformer


@lru_cache(maxsize=1)
def _read(path: Path, sha256: str, inode: int, change_ns: int, size: int) -> dict[str, _Layer]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != sha256:
        raise ValueError("Unverified spatial overlay")
    layers = {}
    project = Transformer.from_crs(4326, 2263, always_xy=True)
    for key, data in json.loads(raw).items():
        polygons = {k: from_wkb(bytes.fromhex(v)) for k, v in data.pop("wkb").items()}
        prepare(list(polygons.values()))
        layers[key] = _Layer(data, polygons, project)
    return layers


def _layer(kind: str = "zcta") -> _Layer | None:
    # Fail closed without making other datasets or the place resolver unavailable.
    try:
        stamp = json.loads((ROOT / "accepted.json").read_bytes())
        if not re.fullmatch(r"\d{8}T\d{6}Z", stamp["edition"]):
            return None
        folder = ROOT / stamp["edition"]
        manifest = (folder / "manifest.json").read_bytes()
        if hashlib.sha256(manifest).hexdigest() != stamp["manifest_sha256"]:
            return None
        meta = json.loads(manifest)
        if meta["version"] != 1 or meta["id"] != "35j5-n34v" or meta["edition"] != folder.name:
            return None
        path = folder / "index.json"
        s = path.stat()
        return _read(path, meta["index_sha256"], s.st_ino, s.st_ctime_ns, s.st_size)[kind]
    except (OSError, ValueError, KeyError, TypeError):
        return None


def codes() -> frozenset[str]:
    """Majority-NYC ZCTAs, not a roster of postal ZIPs or provider regions."""
    layer = _layer()
    return frozenset(layer.polygons) if layer else frozenset()


def _lookup(group: str, key: str, kind: str = "zcta") -> list[str]:
    layer = _layer(kind)
    return list(layer.data[group].get(key, [])) if layer else []


def boroughs(code: str) -> list[str]:
    """Borough land contexts of a ZCTA; not a ZIP-to-county crosswalk."""
    return _lookup("borough", code)


def district_candidates(code: int) -> list[str]:
    return _lookup("district", str(code)) if code in DISTRICTS else []


def district_ntas(code: int) -> list[str]:
    return _lookup("district", str(code), "nta") if code in DISTRICTS else []


def cdta_candidates(code: str) -> list[str]:
    return _lookup("cdta", code)


def tract_candidates(geoid: str) -> list[str]:
    return _lookup("tract", geoid)


def area_key(area: PublicArea) -> str:
    # Distinguish exact NTAs from broader same-name proxies, and duplicate park names.
    return json.dumps(
        [
            area.kind,
            area.borough,
            area.name,
            area.district,
            area.nearby,
            area.note.removeprefix("Partial name; verify intended site. "),
        ]
    )


def _contexts(area: PublicArea, kind: str, *, containing_only: bool = False) -> list[str]:
    """Use the actual public reference, never a borough centroid or long-road midpoint."""
    if area.borough not in BOROUGHS:
        return []
    if area.kind == "street":
        return _lookup("street", area.borough + ":" + area.name, kind)
    if area.kind in {"area", "neighborhood"}:
        labels = _lookup("area", area_key(area), kind)
        if labels or area.kind != "area":
            return labels
        # from_catalogue may substitute its own display punctuation while keeping
        # the one matched footprint. Reuse its rule; never narrow a partial name.
        from backend.app.ai.discovery import search_public
        from backend.app.ai.places import _normalize

        aliases = [
            p
            for p in search_public(area.name, area.borough)
            if p.kind == "area"
            and _normalize(p.name) == _normalize(area.name)
            and area_key(p.model_copy(update={"name": area.name})) == area_key(area)
        ]
        return _lookup("area", area_key(aliases[0]), kind) if len(aliases) == 1 else []
    if area.kind not in {"point", "intersection"} or not (layer := _layer(kind)):
        return []
    lon, lat = area.anchor
    if not (-75 < lon < -73 and 40 < lat < 41):
        return []
    anchor = Point(layer.projection.transform(lon, lat))
    window = anchor.buffer((600 if kind == "zcta" else 400) * FT_M)
    matches = []
    for key, polygon in layer.polygons.items():
        if area.borough not in layer.data["borough"][key] or not polygon.intersects(window):
            continue
        inside = polygon.covers(anchor)
        if containing_only and not inside:
            continue
        common = polygon.intersection(window).area
        if inside or common >= window.area * 0.01:
            matches.append((not inside, -common, key))
    # ZCTAs require a supported containing code. A non-residential NTA can still
    # have useful residential neighbors, e.g. at the edge of a campus or park.
    if kind == "zcta" and not any(not m[0] for m in matches):
        return []
    return [key for _, _, key in sorted(matches)]


def candidates(area: PublicArea) -> list[str]:
    return _contexts(area, "zcta")


def nta_names(area: PublicArea) -> list[str]:
    """Full DCP names only. A shared name does not imply identical provider boundaries."""
    return _contexts(area, "nta")


def method(area: PublicArea) -> str:
    detail = {
        "point": "Public anchor",
        "intersection": "Reference junction node",
        "street": "35 m corridor around all same-name borough roadbeds; may be disconnected",
        "neighborhood": "DCP 25D NTA or broader NTA proxy footprint",
        "area": "250 m outer strip around the named NYC Parks or DCP NTA footprint",
    }.get(area.kind, "Unsupported geography")
    if area.kind in {"point", "intersection"}:
        primary = _contexts(area, "nta", containing_only=True)
        detail += ": " + (
            "residential NTA at point: " + ", ".join(primary)
            if primary
            else "no confirmed residential NTA at point; nearby NTAs only"
        )
        detail += (
            ". Containing first if any, then ≥1% of a 400 m (NTA) or 600 m (ZCTA) "
            "circle before provider filtering"
        )
    else:
        detail += ": at least 1% area overlap, largest first"
    return (
        detail
        + ". DCP NTA / OTI ZCTA proxies, not postal or rental boundaries or walking distances."
    )
