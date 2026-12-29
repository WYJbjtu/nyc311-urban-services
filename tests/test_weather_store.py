"""Station discovery, scoped transport, normalization, site identity and repeatability."""

import csv
import hashlib
import json
import sqlite3
from contextlib import closing
from copy import deepcopy
from pathlib import Path

import httpx
import pytest
from pyproj import Transformer
from shapely import Point, box

from backend.app.ai.weather_store import (
    VARIABLES,
    Cell,
    build,
    canonical_sites,
    coverage,
    parse,
    select_site,
    validate_value,
)
from scripts import weather, weather_verify

SID = "USW00011111"


def catalog_line(sid: str, lat: float = 40.7, lon: float = -74) -> str:
    return f"{sid} {lat:8.4f} {lon:9.4f}    1.2 NY EXAMPLE\n"


def test_discovery_including_history_and_buffer(tmp_path: Path) -> None:
    stations = tmp_path / "stations"
    stations.write_text(
        catalog_line(SID)
        + catalog_line("US100000001", lon=-73.98)
        + catalog_line("US100000002", 40.717, -73.98)
        + catalog_line("US100000003")
    )
    inventory = tmp_path / "inventory"
    inventory.write_text(
        "USW00011111 40.7000 -74.0000 PRCP 1900 2026\n"
        "US100000001 40.7000 -73.9800 SNWD 2025 2025\n"
        "US100000002 40.7170 -73.9800 SNWD 2025 2025\n"
        "US100000003 40.7000 -74.0000 SNWD 1880 2024\n"
    )
    x, y = Transformer.from_crs(4326, 2263, always_xy=True).transform(-74, 40.7)
    polygons = {"MANHATTAN": box(x - 1, y - 1, x + 1, y + 1)}
    found = weather.discover(stations, inventory, polygons, 2)
    assert len(found) == 4 and sum(int(s["eligible"]) for s in found.values()) == 2
    assert found[SID]["borough"] == "MANHATTAN"
    assert found[SID]["variables_2025"] == ["PRCP"]
    nearby = found["US100000001"]
    assert nearby["borough"] is None and nearby["location"] == "buffer"
    assert 1.65 < nearby["distance_km"] < 1.75
    assert found["US100000002"]["status"] == "outside_buffer"
    assert found["US100000003"]["status"] == "no_2025_inventory_overlap"
    with pytest.raises(ValueError, match="authorized"):
        weather.discover(stations, inventory, polygons, 30.01)
    stations.write_text(catalog_line(SID) * 2)
    with pytest.raises(ValueError, match="Duplicate station"):
        weather.discover(stations, inventory, polygons, 30)


def test_shared_edge_rejected() -> None:
    with pytest.raises(ValueError, match="shared borough"):
        weather.locate(Point(0, 0), {"A": box(-1, -1, 0, 0), "B": box(0, 0, 1, 1)}, 30)


def test_scoped_csv_verified_before_cache_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(weather, "RAW", tmp_path)
    requests = []

    def serve(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url.params["startDate"] == "2025-01-01"
        assert request.url.params["endDate"] == "2025-10-31"
        assert request.url.params["stations"] == SID
        assert request.url.params["units"] == "metric"
        assert request.url.params["includeAttributes"] == "true"
        return httpx.Response(200, headers={"Content-Type": "text/csv"}, content=b"payload")

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        name = SID + ".csv"
        source = weather.url(SID)
        receipt = weather.artifact(client, name, source, False)
        assert weather.artifact(client, name, source, True) == receipt
        assert len(requests) == 1 and receipt["bytes"] == 7
        (tmp_path / name).write_bytes(b"corrupt")
        with pytest.raises(ValueError, match="checksum"):
            weather.artifact(client, name, source, True)
        with pytest.raises(FileNotFoundError):
            weather.artifact(client, "missing.csv", source, True)
    with pytest.raises(ValueError, match="identifier"):
        weather.url(SID + "&stations=other")


def fixture(path: Path, rows: list[dict]) -> None:
    with path.open("w", newline="") as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=["STATION", "DATE", *VARIABLES, *(v + "_ATTRIBUTES" for v in VARIABLES)],
            quoting=csv.QUOTE_ALL,
        )
        writer.writeheader()
        for r in rows:
            writer.writerow({"STATION": SID, "DATE": "2025-01-01", **r})


def test_normalization_missing_trace_quality_and_temperature(tmp_path: Path) -> None:
    p = tmp_path / (SID + ".csv")
    fixture(
        p,
        [
            dict(
                PRCP="0.0",
                PRCP_ATTRIBUTES="T,,N",
                SNOW="23.0",
                SNOW_ATTRIBUTES=",,W,2400",
                SNWD="30.0",
                SNWD_ATTRIBUTES=",,W,2400",
                TMIN="-5.5",
                TMIN_ATTRIBUTES=",,W",
                TMAX="-1.0",
                TMAX_ATTRIBUTES=",,W",
                TAVG="21.0",
                TAVG_ATTRIBUTES=",I,W",
            ),
            dict(
                DATE="2025-01-03",
                PRCP="0.0",
                PRCP_ATTRIBUTES=",,N",
                TMIN="8.1",
                TMIN_ATTRIBUTES=",,W",
                TMAX="3.2",
                TMAX_ATTRIBUTES=",,W",
            ),
            dict(
                DATE="2025-01-05",
                PRCP="-1.0",
                PRCP_ATTRIBUTES=",,N",
                TMIN="2.0",
                TMIN_ATTRIBUTES=",,W",
                TMAX="6.0",
                TMAX_ATTRIBUTES=",,W",
                TAVG="11.0",
                TAVG_ATTRIBUTES="H,,2",
            ),
        ],
    )
    actual, excluded = parse(p, SID, weather.url(SID))
    assert [c.value for c in actual if c.variable == "TAVG"] == [-3.25, 4.0]
    assert [c.kind for c in actual if c.variable == "PRCP"] == ["trace", "observed"]
    assert {c.variable: c.value for c in actual if c.variable.startswith("SN")} == {
        "SNOW": 23,
        "SNWD": 30,
    }
    assert {e["reason"] for e in excluded} == {
        "quality_flagged",
        "reversed_extrema",
        "implausible",
        "outside_extrema",
    }
    stats = coverage(actual, {"PRCP", "SNWD", "TMIN", "TMAX", "SNOW"})
    assert stats["days"] == 3
    assert stats["variables"]["PRCP"]["missing"] == 302
    assert stats["variables"]["TAVG"]["derived"] == 2
    assert not stats["variables"]["TAVG"]["source_in_2025_inventory"]
    independent, bad = weather_verify.raw_cells(p)
    assert len(independent) == len(actual) and len(bad) == len(excluded)
    with pytest.raises(ValueError, match="mixed units"):
        parse(p, SID, weather.url(SID).replace("metric", "standard"))


@pytest.mark.parametrize(
    ("value", "flags", "expected"),
    [
        ("3.0", "T,,W", "invalid_trace"),
        ("0.0", "I,,W", "uncertain_measurement"),
        ("0.0", "P,,W", "uncertain_measurement"),
        ("NaN", ",,W", "implausible"),
        ("-9999", ",,W", "missing"),
        ("", "", "missing"),
        ("0.0", ",X,W", "quality_flagged"),
    ],
)
def test_exclusion_reasons(value: str, flags: str, expected: str) -> None:
    assert validate_value("PRCP", value, flags) == expected


@pytest.mark.parametrize(
    ("rows", "reason"),
    [
        ([{}, {}], "Duplicate observation"),
        ([{"DATE": "2025-11-01"}], "Out-of-scope"),
        ([{"STATION": "US100000001"}], "foreign station"),
        ([{"PRCP": "1.0"}], "attributes"),
    ],
)
def test_invalid_source_rows(tmp_path: Path, rows: list[dict], reason: str) -> None:
    p = tmp_path / "data.csv"
    fixture(p, rows)
    with pytest.raises(ValueError, match=reason):
        parse(p, SID, weather.url(SID))


def test_no_double_weight_or_date_splicing() -> None:
    site, other = "USW00094741", "USC00288884"
    stations = {sid: dict(name="TETERBORO AP", lat=40.8589, lon=-74.0561) for sid in [site, other]}
    records = {
        site: [
            Cell(site, "2025-01-01", "PRCP", 1.0, "observed", ",,W"),
            Cell(site, "2025-01-03", "PRCP", 0.0, "observed", ",,W"),
        ],
        other: [
            Cell(other, "2025-01-01", "PRCP", 2.0, "observed", ",,H"),
            Cell(other, "2025-01-02", "PRCP", 0.0, "observed", ",,H"),
        ],
    }
    assert list(canonical_sites(stations, records)) == [site]
    report, chosen, alternate = select_site(site, records)
    assert chosen == records[site] and alternate == records[other]
    assert report["overlap"] == {"conflict": 1, "alternate_only": 1}
    stations[other]["name"] = "DIFFERENT"
    with pytest.raises(ValueError, match="co-location"):
        canonical_sites(stations, records)


def test_repeatable_sqlite_and_failed_refresh(tmp_path: Path) -> None:
    raw = tmp_path / "raw"
    raw.mkdir()
    p = raw / (SID + ".csv")
    fixture(p, [dict(PRCP="1.0", PRCP_ATTRIBUTES=",,N")])
    record = dict(
        id=SID,
        name="EXAMPLE",
        lat=40.7,
        lon=-74.0,
        elevation_m=None,
        network="WBAN",
        borough="MANHATTAN",
        distance_km=0.0,
        status="retrieved",
        eligible=True,
        variables_2025=["PRCP"],
        source=dict(file=p.name, url=weather.url(SID)),
    )
    discovery = dict(stations={SID: record})
    build(tmp_path, deepcopy(discovery))
    dbfile = tmp_path / "accepted.sqlite"
    sha = hashlib.sha256(dbfile.read_bytes()).hexdigest()
    build(tmp_path, deepcopy(discovery))
    assert json.loads((tmp_path / "accepted.json").read_text())["sqlite_sha256"] == sha
    record["status"] = "inaccessible"
    with pytest.raises(ValueError, match="Incomplete acquisition"):
        build(tmp_path, discovery)
    assert hashlib.sha256(dbfile.read_bytes()).hexdigest() == sha
    with closing(sqlite3.connect(dbfile)) as db:
        assert db.execute("SELECT station,variable,value,unit FROM observations").fetchall() == [
            (SID, "PRCP", 1.0, "mm")
        ]
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("INSERT INTO observations SELECT * FROM observations")
