"""Independent checks: uv run --locked --with scipy python -m scripts.verify_transit_walk.

Run explicitly against the accepted network, not during application startup. The
extra independent numerical implementation is not a CityQuery runtime dependency.
"""

import json
from math import ceil, hypot
from time import perf_counter

import numpy as np
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import dijkstra

from backend.app.services.transit_store import active
from backend.app.services.transit_walk import Endpoint, Walk

CASES: list[tuple[Endpoint, Endpoint, int, bool]] = [
    ("subway:S31", "siferry:stgeorge", 500, True),
    ("subway:128", "lirr:237", 500, True),
    ("subway:G06", "lirr:102", 500, True),
    ("subway:631", "mnr:1", 500, True),
    ("subway:B06", "subway:B08", 3000, False),  # Roosevelt Island, not a pedestrian tunnel
    ("subway:640", "subway:A40", 3000, True),  # Brooklyn Bridge
    ("subway:M18", "subway:M16", 3000, True),  # Williamsburg Bridge
    ((-73.9638012, 40.807987), "subway:117", 1000, True),  # Broadway at W 116 St
    ((-73.986599593468, 40.694123777113), "subway:A41", 1000, True),  # NYU Tandon
    ((-73.887208193818, 40.860966772194), "mnr:56", 1000, True),  # Fordham Rose Hill
]


def validate() -> dict:
    root = active()
    walk = Walk(root)
    folder = root / "walk"
    xy = np.load(folder / "points.npy", mmap_mode="r")
    counts = np.load(folder / "offset.npy", mmap_mode="r")
    destinations = np.load(folder / "neighbor.npy", mmap_mode="r")
    # Recompute every edge from positions; don't trust saved lengths or weights.
    origins = np.repeat(np.arange(len(xy), dtype=np.int32), np.diff(counts))
    dx, dy = (xy[destinations] - xy[origins]).T
    lengths = np.maximum(1.0, np.rint(np.hypot(dx, dy)))
    del origins, dx, dy
    graph = csr_matrix((lengths, destinations, counts), shape=(len(xy), len(xy)))
    results = []
    for a, b, meters, expect in CASES:
        starts = walk._starts(a)
        ends = walk._starts(b)
        if not starts or not ends:
            raise ValueError(f"Missing terminal access: {a} → {b}")
        best = float("inf")
        for index, (gap, _) in starts.items():
            distances = dijkstra(graph, indices=index, limit=meters * 100)
            for target, (egress, _) in ends.items():
                best = min(best, gap + distances[target] + egress)
        reference = ceil(best / 125) if best <= meters * 100 else None
        start = perf_counter()
        seconds = walk.direct(a, b, meters)
        elapsed = (perf_counter() - start) * 1000
        if seconds != reference or (seconds is not None) != expect:
            raise ValueError(f"Street oracle disagrees: {a} → {b}, {seconds} vs {reference}")
        if walk.direct(b, a, meters) != seconds:
            raise ValueError("Pedestrian profile is not symmetric")
        if isinstance(b, str) and walk.paths(a, meters).get(b) != seconds:
            raise ValueError("Stop access is inconsistent with direct routing")
        if expect:
            path = walk.geometry(a, b)
            distance = sum(
                hypot((x2 - x1) * 84_500, (y2 - y1) * 111_050)
                for (x1, y1), (x2, y2) in zip(path, path[1:], strict=False)
            )
            if abs(distance - best / 100) > 1:
                raise ValueError("Walking geometry disagrees with computed street length")
        results.append(
            {
                "from": a,
                "to": b,
                "limit_m": meters,
                "reference_m": best / 100 if expect else None,
                "seconds": seconds,
                "latency_ms": round(elapsed, 2),
            }
        )
    return {"edition": root.name, "arcs_checked": len(lengths), "cases": results}


if __name__ == "__main__":
    print(json.dumps(validate(), indent=2))
