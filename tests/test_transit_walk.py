"""Non-network fixtures for pedestrian access, barriers and street traversal."""

import json
from pathlib import Path

import numpy as np
import pytest

from backend.app.services.transit_walk import Walk, unproject
from scripts.transit_walk import barrier, components, entrances, walkable


@pytest.mark.parametrize(
    "tags",
    [
        {"highway": "motorway"},
        {"highway": "footway", "access": "private"},
        {"highway": "residential", "foot": "no"},
        {"highway": "path", "foot:conditional": "no @ (sunset-sunrise)"},
        {"highway": "steps", "oneway:foot": "yes"},
        {"highway": "steps", "conveying": "backward"},
        {"highway": "primary", "bridge": "yes"},
        {"highway": "tertiary", "sidewalk": "separate"},
        {"highway": "service", "service": "driveway"},
        {"highway": "footway", "crossing": "no"},
    ],
)
def test_non_public_or_directed(tags: dict[str, str]) -> None:
    assert not walkable(tags)


def test_public_walkway_grade() -> None:
    assert walkable({"highway": "footway", "bridge": "yes"})
    assert walkable({"highway": "path", "tunnel": "yes"})
    assert walkable({"highway": "footway", "footway": "crossing"})
    assert barrier({"railway": "rail"})
    assert not barrier({"railway": "rail", "tunnel": "yes"})
    assert barrier({"natural": "coastline"})
    assert barrier({"highway": "trunk"})
    assert barrier({"barrier": "fence"})


def tiny_walk(root: Path) -> Walk:
    # A and B are just 10 m apart but separated by a canal. The path goes up
    # 30 m, over a bridge and back. A different grade crosses the bridge at
    # the same coordinates as node 2, but node 6 has no stairs to the bridge.
    points = [
        (500, 500),
        (500, 3500),
        (1000, 3500),
        (1500, 3500),
        (1500, 500),
        (1000, 2500),
        (1000, 3500),
        (1000, 4500),
    ]
    folder = root / "walk"
    folder.mkdir()
    arrays = {
        "points": points,
        "offset": [0, 1, 3, 5, 7, 8, 9, 11, 12],
        "neighbor": [1, 0, 2, 1, 3, 2, 4, 3, 6, 5, 7, 6],
        "length": [3000, 3000, 500, 500, 500, 500, 3000, 3000, 1000, 1000, 1000, 1000],
        "grid": [0, 1, 3, 4],
        "cells": [0, 0, 0, 0],
        "barriers": [[(1000, 0), (1000, 5000)], [(1700, 0), (1700, 5000)]],
    }
    for key, values in arrays.items():
        np.save(folder / key, np.asarray(values, dtype=np.int32))
    access = {
        name: [[node, 0, unproject(*points[node])]] for name, node in [("A", 0), ("B", 4), ("C", 5)]
    }
    (folder / "access.json").write_text(json.dumps(access))
    return Walk(root)


def test_bridge_detour_and_separate_crossing(tmp_path: Path) -> None:
    w = tiny_walk(tmp_path)
    assert w.paths("A", 69) == {"A": 0}
    assert w.paths("A", 70) == {"A": 0, "B": 56}
    assert w.direct("A", "B", 70) == w.direct("B", "A", 70) == 56
    assert w.direct("A", "B", 69) is None
    assert w.direct("A", "C", 5000) is None
    assert w.geometry("A", "C") == []
    assert unproject(1000, 3500) in w.geometry("A", "B")
    assert sorted(w.transfers()) == [("A", "B", 56), ("B", "A", 56)]
    assert w.paths(tuple(unproject(1800, 500)), 100) == {}  # outside the fence
    assert w.paths(tuple(unproject(300, 500)), 72)["B"] == 58  # includes the 2 m spur
    assert w.direct((-72.2, 41.7), "A", 5000) is None  # outside the extract
    connected, stats = components(w.streets.offset, w.streets.neighbor)
    assert not connected.any()
    assert stats == {"walk_components": 2, "walk_largest": 5, "walk_small_nodes": 8}


def test_shared_complex_doors_exclude_one_way_entrances(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    (raw / "entrances.csv").write_text(
        "gtfs_stop_id,complex_id,entry_allowed,exit_allowed,entrance_longitude,entrance_latitude\n"
        "A12; D13,1,YES,YES,-73.94,40.82\n"
        "A12,1,YES,NO,-73.941,40.82\n"
        "A12,1,NO,YES,-73.942,40.82\n"
    )
    (raw / "stations.csv").write_text("gtfs_stop_id,complex_id\nA12,1\nD13,1\nZ,1\nX,1\nY,2\n")
    stops = {"subway:Z": (-73.94, 40.821), "subway:X": (-74, 40.7), "subway:Y": (-73.94, 40.82)}
    doors = entrances(tmp_path, stops)
    assert set(doors) == {"subway:A12", "subway:D13", "subway:Z"}
    assert all(coords == [(-73.94, 40.82)] for coords in doors.values())
