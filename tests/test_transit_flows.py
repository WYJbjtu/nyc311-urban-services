"""Supplementary MTA O-D profiles: exact crosswalk, no hidden averaging or provider polling."""

from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from backend.app.api.transit_flows import router
from backend.app.services import transit_flows as od

PAIR = {"origin": "subway:A", "destination": "subway:B", "month": "2025-02"}
ROW = {
    "year": "2025",
    "month": "2",
    "origin_station_complex_id": "12",
    "destination_station_complex_id": "13",
    "origin_station_complex_name": "A (1,2)",
    "destination_station_complex_name": "B (3)",
    "day_of_week": "Thursday",
    "hour_of_day": "17",
    "estimated_average_ridership": "19.625",
}


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, list[dict]]:
    monkeypatch.setattr(od.transit_store, "active", lambda: tmp_path)
    groups = {
        "subway:A": "12",
        "subway:A2": "12",
        "subway:B": "13",
        "subway:S": "14",
        "subway:yard": "18",
    }
    public = {
        k: {"mode": "sir" if k == "subway:S" else "subway"} for k in groups if k != "subway:yard"
    }
    monkeypatch.setattr(od.transit_geo, "_complexes", lambda _: groups)
    monkeypatch.setattr(od.transit_geo, "_catalog", lambda _: SimpleNamespace(stops=public))
    monkeypatch.setattr(od, "_cache", OrderedDict())
    monkeypatch.setattr(od, "_retry_at", 0.0)
    calls = []

    @contextmanager
    def data(method: str, url: str, **kw: object) -> Iterator[httpx.Response]:
        assert method == "GET" and not kw["trust_env"] and not kw["follow_redirects"]
        params = kw["params"]
        assert isinstance(params, dict)
        calls.append(dict(url=url, **params))
        yield httpx.Response(
            200,
            json=[
                ROW,
                {
                    **ROW,
                    "day_of_week": "Monday",
                    "hour_of_day": "0",
                    "estimated_average_ridership": "0",
                },
            ],
            request=httpx.Request(method, url),
        )

    monkeypatch.setattr(od.httpx, "stream", data)
    app = FastAPI()
    app.include_router(router)
    return TestClient(app), calls


def test_estimates_are_not_summed_and_aliases_use_same_cache(
    service: tuple[TestClient, list[dict]],
) -> None:
    client, calls = service
    profile = client.get("/flows", params=PAIR).json()
    assert profile["rows"] == [
        {"day": "Monday", "hour": 0, "average": 0.0},
        {"day": "Thursday", "hour": 17, "average": 19.625},
    ]
    assert not profile["cached"] and profile["origin"] == "12" and profile["destination"] == "13"
    assert client.get("/flows", params={**PAIR, "origin": "subway:A2"}).json()["cached"]
    assert len(calls) == 1
    call = calls[0]
    assert call["url"] == "https://data.ny.gov/resource/y2qv-fytt.json" and call["$limit"] == 169
    assert (
        call["origin_station_complex_id"] == "12" and call["destination_station_complex_id"] == "13"
    )
    assert "subway:" not in str(call)
    # Reversing the pair cannot reuse the first result. Reject the mismatched mock payload.
    assert (
        client.get(
            "/flows", params={**PAIR, "origin": "subway:B", "destination": "subway:A"}
        ).status_code
        == 503
    )
    assert len(calls) == 2


def test_selection_is_closed_before_provider_access(service: tuple[TestClient, list[dict]]) -> None:
    client, calls = service
    for invalid in (
        {"origin": "subway:S"},
        {"origin": "subway:yard"},
        {"origin": "subway:unknown"},
        {"origin": "place:A"},
        {"destination": "subway:A2"},
        {"origin": "subway:12 or 1=1"},
        {"month": "2024-12"},
        {"month": "2025-13"},
        {"month": "9999-10"},
        {"$where": "1=1"},
    ):
        assert client.get("/flows", params={**PAIR, **invalid}).status_code == 422
    assert not calls


@pytest.mark.parametrize(
    "rows",
    [
        [ROW, ROW],
        [{**ROW, "estimated_average_ridership": "NaN"}],
        [{**ROW, "estimated_average_ridership": "-1"}],
        [{**ROW, "day_of_week": "Other"}],
        [{**ROW, "hour_of_day": "24"}],
        [{**ROW, "month": "4"}],
        [ROW] * 169,
    ],
)
def test_source_drift_and_duplicate_cells_fail_closed(rows: list[dict]) -> None:
    with pytest.raises(ValueError):
        od._parse(rows, {"month": "2"})
    assert od._parse([], {"month": "2"})["rows"] == []


def test_rate_limit_obeys_backoff(
    service: tuple[TestClient, list[dict]], monkeypatch: pytest.MonkeyPatch
) -> None:
    client, calls = service

    @contextmanager
    def busy(method: str, url: str, **kw: object) -> Iterator[httpx.Response]:
        calls.append({"url": url})
        yield httpx.Response(429, headers={"Retry-After": "90"})

    monkeypatch.setattr(od.httpx, "stream", busy)
    for _ in range(2):
        assert client.get("/flows", params=PAIR).status_code == 429
    assert len(calls) == 1
