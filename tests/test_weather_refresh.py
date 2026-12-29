"""Weather-only publication and calendar regression checks. No network, DB or model."""

import json
import os
import sys
from datetime import UTC, date, datetime, timedelta
from email.utils import format_datetime
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
from pyproj import Transformer
from shapely import box

from backend.app.ai import weather as studies
from backend.app.ai import weather_store as stores
from backend.app.ai.datasets import Point, Series, Study
from backend.app.ai.weather_stats import association
from scripts import refresh_weather as refresh
from scripts import weather, weather_extra

KEY = "2026-12-22-0123456789abcdef"


def test_update_probe_retries_handshake_and_honors_source_delay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    paused = Mock()
    monkeypatch.setattr(weather.time, "sleep", paused)
    responses = iter(
        [
            httpx.ConnectTimeout("TLS handshake"),
            httpx.Response(429, headers={"Retry-After": "9"}),
            httpx.Response(200),
        ]
    )

    def serve(request: httpx.Request) -> httpx.Response:
        assert request.method == "HEAD"
        response = next(responses)
        if isinstance(response, Exception):
            raise response
        return response

    with httpx.Client(transport=httpx.MockTransport(serve)) as client:
        assert refresh.indicator(client, "HEAD", "https://example.org/metadata").is_success
    assert [step.args[0] for step in paused.call_args_list] == [1, 9]


@pytest.mark.parametrize(
    ("code", "retry", "tries"), [(403, None, 1), (429, "600", 1), (503, None, 3)]
)
def test_update_probe_stops_on_denial_or_retry_exhaustion(
    monkeypatch: pytest.MonkeyPatch, code: int, retry: str | None, tries: int
) -> None:
    paused = Mock()
    monkeypatch.setattr(weather.time, "sleep", paused)
    answer = Mock(
        side_effect=lambda request: httpx.Response(
            code, headers={"Retry-After": retry} if retry else {}
        )
    )
    with (
        httpx.Client(transport=httpx.MockTransport(answer)) as client,
        pytest.raises(httpx.HTTPStatusError),
    ):
        refresh.indicator(client, "GET", "https://example.org/inventory")
    assert answer.call_count == tries and paused.call_count == tries - 1


def test_retry_after_http_date(monkeypatch: pytest.MonkeyPatch) -> None:
    paused = Mock()
    monkeypatch.setattr(weather.time, "sleep", paused)
    retry = format_datetime(datetime.now(UTC) + timedelta(seconds=60), usegmt=True)
    response = httpx.Response(
        429, headers={"Retry-After": retry}, request=httpx.Request("GET", "https://example.org")
    )
    with pytest.raises(httpx.HTTPStatusError) as exc:
        response.raise_for_status()
    weather.retry_transient(exc.value, 1)
    assert 57 <= paused.call_args.args[0] <= 60


def test_calendar_expands_to_2026_stations_and_accounts_for_fall_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    catalog = tmp_path / "stations"
    catalog.write_text("USW00011111  40.7000  -74.0000    1.2 NY NEW\n")
    inventory = tmp_path / "inventory"
    inventory.write_text("USW00011111 40.7000 -74.0000 SNWD 2026 2026\n")
    x, y = Transformer.from_crs(4326, 2263, always_xy=True).transform(-74, 40.7)
    monkeypatch.setattr(weather, "END", date(2026, 12, 22))
    candidate = weather.discover(
        catalog, inventory, {"MANHATTAN": box(x - 1, y - 1, x + 1, y + 1)}, 30
    )["USW00011111"]
    assert candidate["eligible"] and not candidate["variables_2025"]
    assert "endDate=2026-12-22" in weather.url(candidate["id"])
    monkeypatch.setattr(weather_extra, "DAYS", 721)
    midnight = datetime(2026, 11, 1, 4, tzinfo=UTC)
    series = weather_extra.summarize({midnight + timedelta(hours=h): float(h) for h in range(26)})
    index = (date(2026, 11, 1) - stores.START).days
    assert series[index] == ("2026-11-01", 25, 25, 25, 12.0)
    assert series[index + 1] == ("2026-11-02", 24, 1, 1, None)


def test_named_weather_panels_do_not_request_unjoinable_boroughs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    collect = Mock(return_value=[])
    monkeypatch.setattr(studies.semantic, "collect", collect)
    studies.counts(Mock(), Study(operation="association", by_borough=True))
    assert collect.call_args.args[1].boroughs == list(studies.BOROUGHS)
    studies.counts(Mock(), Study(operation="association"))
    assert collect.call_args.args[1].boroughs == []


def test_within_calendar_month_weekday_keeps_the_two_januaries_separate() -> None:
    points = [
        Point(date=day, value=temp, count=n, contributors=1, derived=0)
        for day, temp, n in [
            ("2025-01-01", 1, 7),
            ("2025-01-08", 2, 5),
            ("2026-01-07", 11, 22),
            ("2026-01-14", 12, 20),
        ]
    ]
    series = Series(method="station", label="reference", members=[], points=points)
    metrics = association(series, 0, 0, Study(operation="association"), None)[0].metrics
    assert metrics["pearson"] > 0 and metrics["within_month_weekday_r"] == -1


def test_preliminary_grid_retains_gaps_and_rejects_wrong_vintage() -> None:
    cells = ["cty", "30005", "NY: Bronx County", "2026", "12", "PRCP", "0.0", "-999.99", "2.5"]
    row = ",".join(cells + ["-999.99"] * 28)
    assert weather_extra.grid_row(row, "005", 12, "PRCP", 2026, preliminary=True) == [
        ("2026-12-01", 0.0),
        ("2026-12-03", 2.5),
    ]
    with pytest.raises(ValueError, match="missing"):
        weather_extra.grid_row(row, "005", 12, "PRCP", 2026)
    with pytest.raises(ValueError, match="temporal"):
        weather_extra.grid_row(row, "005", 12, "PRCP", 2025, preliminary=True)


def test_research_cannot_read_a_staged_edition(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer = tmp_path / "current.json"
    weather.save(pointer, {"current": None})
    monkeypatch.setattr(stores, "POINTER", pointer)
    monkeypatch.setenv("CITYQUERY_WEATHER_STAGE", KEY)
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    assert stores.selected_key() is None
    for invalid in ["../legacy", "2027-01-01-0123456789abcdef", "2025-02-29-0123456789abcdef"]:
        with pytest.raises(ValueError):
            stores.edition_path(invalid)


def test_failed_verification_preserves_pointer_and_resumes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pointer = tmp_path / "current.json"
    weather.save(pointer, {"current": None})
    (tmp_path / KEY).mkdir()
    stage = tmp_path / "stage.json"
    weather.save(stage, {"key": KEY, "indicators": {}})
    monkeypatch.setattr(stores, "VERSIONS", tmp_path)
    monkeypatch.setattr(stores, "LOCAL", tmp_path)
    monkeypatch.setattr(refresh, "VERSIONS", tmp_path)
    monkeypatch.setattr(refresh, "POINTER", pointer)
    monkeypatch.setattr(sys, "argv", ["refresh_weather", "refresh"])
    calls = []

    def run(key: str, module: str, *args: str) -> None:
        calls.append((key, module, *args))
        if module == "scripts.weather_extra_verify" and len(calls) == 4:
            raise ValueError("Interrupted")
        if args == ("publish",):
            weather.save(tmp_path / KEY / "status.json", {})

    monkeypatch.setattr(refresh, "run", run)
    previous = os.umask(0o077)
    try:
        with pytest.raises(ValueError, match="Interrupted"):
            refresh.main()
        assert stage.exists() and json.loads(pointer.read_bytes()) == {"current": None}
        refresh.main()
        assert not stage.exists() and json.loads(pointer.read_bytes()) == {
            "current": KEY,
            "previous": None,
        }
        weather.save(stage, {"key": KEY, "indicators": {}})
        calls.clear()
        refresh.main()
        assert calls == [(KEY, "scripts.weather_audit", "verify")]
        monkeypatch.setattr(sys, "argv", ["refresh_weather", "rollback"])
        refresh.main()
        assert json.loads(pointer.read_bytes()) == {"current": None, "previous": KEY}
    finally:
        os.umask(previous)
