"""Viewport-only access to local, public drawing indexes, not analytical geography."""

import json
import sqlite3
from contextlib import ExitStack, closing
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from shapely import Geometry, box, from_wkb, prepare

from backend.app.db.edition import reference_pointer, sha256, stamp
from backend.app.local_paths import DATA

ROOT = DATA / "atlas/base"
LAYER_LIMIT = 5_000_000


@lru_cache(maxsize=4)
def verify(path: Path, identity: tuple[int, int, int], digest: str) -> None:
    if sha256(path) != digest or stamp(path) != identity:
        raise ValueError("Unexpected basemap image")


def _open(path: Path, digest: str) -> sqlite3.Connection:
    if path.resolve() != path or path.parent not in (ROOT, ROOT / "regional"):
        raise ValueError("Linked basemap")
    verify(path, stamp(path), digest)
    return sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)


@lru_cache(maxsize=2)
def _extent(path: Path, digest: str) -> tuple[Geometry, Geometry]:
    with closing(_open(path, digest)) as db:
        region, city = db.execute("SELECT coverage,city FROM extent").fetchone()
    region, city = from_wkb(region), from_wkb(city)
    prepare(region)
    prepare(city)
    return region, city


def validation(edition: str) -> dict | None:
    """Read the optional offline Lab measurement only for the exact GTFS + map pair."""
    path = ROOT.parents[1] / "phase3b-geo/verified.json"
    try:
        if path.resolve() != path or stamp(path)[2] > 1024:
            return None
        result = json.loads(path.read_bytes())
        digest = json.loads(reference_pointer(ROOT / "regional/index.json"))["sha256"]
        if result["edition"] != edition or result["geometry"] != digest:
            return None
        checked = datetime.fromisoformat(result["checked"])
        keys = ("rail", "intersections", "samples", "vertices")
        if not all(type(result[k]) is int and result[k] >= 0 for k in keys):
            return None
        return {"checked": checked.isoformat(), **{k: result[k] for k in keys}}
    except (OSError, ValueError, KeyError, TypeError):
        return None


def viewport(west: float, south: float, east: float, north: float, zoom: int) -> bytes:
    layers: dict[str, list[bytes]] = {
        "land": [],
        "regional_land": [],
        "water": [],
        "parks": [],
        "roads": [],
        "buildings": [],
    }
    notes = []
    with ExitStack() as stack:
        images = []
        if zoom >= 11:
            digest = json.loads(reference_pointer(ROOT / "index.json"))["sha256"]
            images.append(stack.enter_context(closing(_open(ROOT / "base.sqlite", digest))))
        pointer = ROOT / "regional/index.json"
        if pointer.exists():
            manifest = json.loads(reference_pointer(pointer))
            digest = manifest["sha256"]
            path = pointer.parent / f"regional-{digest[:16]}.sqlite"
            images.append(stack.enter_context(closing(_open(path, digest))))
            region, city = _extent(path, digest)
            bounds = box(west, south, east, north)
            if not region.covers(bounds):
                notes.append("Grey hatching marks missing map coverage, not water.")
            if not city.covers(bounds):
                notes.append(
                    "Outside NYC: regional context only. "
                    "Buildings are partial; NYC statistics do not apply."
                )
        if zoom < 11:
            notes.append("Regional journey · zoom in for streets.")

        def draw(index: str, detail: int) -> bool:
            size = 0
            for db in images[-1:] if index == "overview" else images:
                # Keep the R-tree as the outer loop, then use rowid lookups for matching shapes.
                rows = db.execute(
                    f"""SELECT f.kind,f.payload FROM {index} AS bounds CROSS JOIN features AS f
                    WHERE bounds.west<=? AND bounds.east>=? AND bounds.south<=? AND bounds.north>=?
                    AND f.rowid=bounds.id AND ? BETWEEN f.low AND f.high""",
                    (east, west, north, south, detail),
                )
                for kind, payload in rows:
                    size += len(payload)
                    if size > LAYER_LIMIT:
                        return False
                    layers[kind].append(payload)
            return True

        # Never send a spatially biased first-N sample. Fall back to the complete
        # major-road overview or omit the entire footprint layer with a notice.
        if not draw("overview" if zoom < 11 else "context", zoom):
            for items in layers.values():
                items.clear()
            if zoom > 12 and draw("context", 12):
                notes.append("Showing major corridors only. Zoom in for street detail.")
            else:
                for items in layers.values():
                    items.clear()
                if not pointer.exists() or zoom < 11 or not draw("overview", 10):
                    raise ValueError("Unexpected geometry density")
                notes.append("Regional journey · zoom in for streets.")
        elif zoom >= 16 and not draw("footprints", zoom):
            layers["buildings"].clear()
            notes.append("Zoom in to show buildings in this dense area.")
    if not pointer.exists() and not any(layers.values()):
        notes.append("Grey hatching marks missing map coverage, not water.")
    # Serialized by the trusted offline builder; never insert request values into JSON.
    layers["notes"] = [json.dumps(note).encode() for note in notes]
    return (
        b"{"
        + b",".join(
            b'"' + key.encode() + b'":[' + b",".join(items) + b"]" for key, items in layers.items()
        )
        + b"}"
    )
