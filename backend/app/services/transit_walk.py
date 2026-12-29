"""Local public footways. Node identity, not a 2-D crossing, connects two ways."""

import json
from collections import defaultdict
from collections.abc import Iterator
from functools import cached_property, lru_cache
from heapq import heappop, heappush
from math import ceil
from pathlib import Path

import numpy as np
from shapely import LineString, STRtree, linestrings

Point = tuple[float, float]
Endpoint = Point | str
# Local equirectangular projection, integer centimetres, centred in the city.
LX, LY = 8_450_000, 11_105_000
PACE = 125  # cm/s; not an accessible-routing profile
CELL = 5_000  # 50 m, at least the maximum snap distance
TRANSFER_M = 500


def project(point: Point) -> tuple[int, int]:
    return round((point[0] + 74) * LX), round((point[1] - 40.7) * LY)


def unproject(x: int, y: int) -> list[float]:
    return [round(x / LX - 74, 7), round(y / LY + 40.7, 7)]


class Streets:
    """Shared read-only CSR arrays. Edge lengths include every OSM shape point."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

        def array(name: str) -> np.ndarray:
            return np.load(folder / f"{name}.npy", mmap_mode="r", allow_pickle=False)

        self.xy = array("points")
        self.offset = memoryview(array("offset"))
        self.neighbor = memoryview(array("neighbor"))
        self.length = memoryview(array("length"))
        self.grid = array("grid")
        self.cells = array("cells")

    @cached_property
    def barriers(self) -> STRtree:
        return STRtree(linestrings(np.load(self.folder / "barriers.npy", allow_pickle=False)))

    def snap(self, point: Point, radius: int) -> tuple[int, int] | None:
        """Shortest unobstructed local connector, never a new through-edge."""
        x, y = project(point)
        if abs(x) > 6_000_000 or abs(y) > 5_000_000:
            return None
        key = x // CELL * 10_000 + y // CELL
        # Match the index dtype; int64 queries would copy the entire mmap on each snap.
        window = np.array([key + i + j for i in (-10000, 0, 10000) for j in (-1, 2)], np.int32)
        cuts = np.searchsorted(self.cells, window)
        nodes = np.concatenate([self.grid[a:b] for a, b in cuts.reshape(-1, 2)])
        delta = self.xy[nodes] - (x, y)
        square = np.sum(delta * delta, axis=1)
        for i in square.argsort():
            length = ceil(float(square[i]) ** 0.5)
            if length > radius * 100:
                break
            node = int(nodes[i])
            if (
                not length
                or not self.barriers.query(
                    LineString([(x, y), self.xy[node]]), predicate="intersects"
                ).size
            ):
                return node, length
        return None

    def reach(
        self, starts: dict[int, int], limit: int, parent: dict[int, int] | None = None
    ) -> Iterator[tuple[int, int]]:
        """Truncated multi-source Dijkstra; all distances are in centimetres."""
        offset, neighbor, length = self.offset, self.neighbor, self.length
        best = starts.copy()
        queue: list[tuple[int, int]] = []
        for node, gap in starts.items():
            if gap <= limit:
                heappush(queue, (gap, node))
        while queue:
            dist, u = heappop(queue)
            if best[u] != dist:
                continue
            yield u, dist
            for k in range(offset[u], offset[u + 1]):
                v, cost = neighbor[k], dist + length[k]
                if cost <= limit and cost < best.get(v, limit + 1):
                    best[v] = cost
                    heappush(queue, (cost, v))
                    if parent is not None:
                        parent[v] = u


# Read-only public waypoints, with measured connector cost and no implicit shortcut
# between two entrances of the same station during a search.
Access = dict[int, tuple[int, Point]]


class Walk:
    def __init__(self, root: Path) -> None:
        folder = root / "walk"
        self.streets = Streets(folder)
        self._cached = lru_cache(maxsize=1024)(self._paths)
        self.access: dict[str, Access] = {}
        self.by_node: dict[int, list[tuple[str, int]]] = defaultdict(list)
        for key, entries in json.loads((folder / "access.json").read_bytes()).items():
            self.access[key] = {node: (gap, tuple(point)) for node, gap, point in entries}
            for node, (gap, _) in self.access[key].items():
                self.by_node[node].append((key, gap))

    def _starts(self, source: Endpoint) -> Access:
        if isinstance(source, str):
            return self.access.get(source, {})
        candidate = self.streets.snap(source, 50)
        return {candidate[0]: (candidate[1], source)} if candidate else {}

    def paths(self, point: Endpoint, meters: int) -> dict[str, int]:
        """Street walking seconds only. The caller adds platform/boarding margins."""
        return self._cached(point, meters).copy()

    def _paths(self, point: Endpoint, meters: int) -> dict[str, int]:
        result: dict[str, int] = (
            {point: 0} if isinstance(point, str) and point in self.access else {}
        )
        limit = meters * 100
        starts = {node: gap for node, (gap, _) in self._starts(point).items()}
        for node, dist in self.streets.reach(starts, limit):
            for stop, gap in self.by_node.get(node, ()):
                if dist + gap <= limit:
                    seconds = ceil((dist + gap) / PACE)
                    if stop not in result or result[stop] > seconds:
                        result[stop] = seconds
        return result

    def transfers(self) -> Iterator[tuple[str, str, int]]:
        # The profile uses only two-way footways and two-way entrances.
        for source in self.access:
            for target, cost in self._paths(source, TRANSFER_M).items():
                if source < target:
                    yield source, target, cost
                    yield target, source, cost

    def _route(
        self, start: Access, end: Access, meters: int, parents: dict[int, int] | None = None
    ) -> tuple[int | None, int]:
        if not start or not end:
            return None, 0
        distances = {node: gap for node, (gap, _) in start.items()}
        winner, cost = None, meters * 100 + 1
        for node, dist in self.streets.reach(distances, cost - 1, parents):
            if dist >= cost:
                break
            if node in end and dist + end[node][0] < cost:
                winner, cost = node, dist + end[node][0]
        return winner, cost

    def direct(self, a: Endpoint, b: Endpoint, meters: int) -> int | None:
        """Time a pure walk only if the entire path fits the specified radius."""
        if a == b:
            return 0
        winner, cost = self._route(self._starts(a), self._starts(b), meters)
        return None if winner is None else ceil(cost / PACE)

    def geometry(self, a: Endpoint, b: Endpoint) -> list[list[float]]:
        start, end = self._starts(a), self._starts(b)
        parents: dict[int, int] = {}
        winner, _ = self._route(start, end, 5000, parents)
        if winner is None:
            return []
        points = [list(end[winner][1])]
        while True:
            x, y = self.streets.xy[winner]
            points.append(unproject(int(x), int(y)))
            if winner not in parents:
                break
            winner = parents[winner]
        points.append(list(start[winner][1]))
        return points[::-1]
