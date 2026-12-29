"""ACS period selection, coverage, normalization and transactional annual refresh. No HTTP."""

import json
from collections import Counter
from datetime import date
from pathlib import Path

import httpx
import pytest
from pydantic import ValidationError

from backend.app.ai import acs_store as store
from backend.app.ai import profiles
from backend.app.ai.acs_metrics import MEASURES
from scripts import acs
from scripts import refresh_acs as refresh

accepted = pytest.mark.skipif(
    not (store.ANNUAL_ROOT / "accepted.json").is_file(), reason="Local ACS1 release absent"
)


def test_annual_extraction_excludes_tracts_and_not_just_non_nyc_counties(tmp_path: Path) -> None:
    name = refresh.filename("B01003")
    data = (
        b"GEO_ID|B01003_E001|B01003_M001\n"
        b"1400000US36005000100|123|4\n0500000US36003|999|5\n"
        b"0500000US36005|456|6\n1600000US3651000|789|7\n"
    )
    result = acs.subset(httpx.Response(200, content=data), tmp_path / name, name)
    assert result["retained_lines"] == 3
    assert (tmp_path / name).read_bytes().splitlines()[1:] == data.splitlines()[-2:]


def test_vintages_are_closed_and_never_backfilled_at_tract_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    auto = profiles.Profile(metrics=["population"])
    monkeypatch.delenv("CITYQUERY_RESEARCH", raising=False)
    assert auto.dataset == "acs5_2024"
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    assert auto.dataset == "acs1_2025"
    assert profiles.Profile(metrics=["rent"], districts=[204]).dataset == "acs5_2024"
    assert profiles.Profile(denominator="occupied", vintage="acs5_2024").dataset == "acs5_2024"
    with pytest.raises(ValidationError):
        profiles.Profile(metrics=["rent"], districts=[204], vintage="acs1_2025")
    with pytest.raises(ValidationError):
        profiles.Profile(metrics=["rent"], vintage="acs1_2026")


def test_weather_is_optional_and_never_shortens_explicit_311_dates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from backend.app.ai import datasets

    monkeypatch.setattr(profiles, "WEATHER_COVERAGE", {"scaled_through": "2025-01-29"})
    monkeypatch.setattr(datasets, "WEATHER_END", "2025-01-30")
    defaults = profiles.Profile(denominator="population", exposure={"below": 0})
    assert defaults.end_inclusive == "2025-01-29"
    plain = profiles.Profile(denominator="population", end_inclusive="2025-01-31")
    assert plain.study().requests().end_inclusive == "2025-01-31"
    assert plain.study().by_borough and plain.study().requests().boroughs == plain.areas
    with pytest.raises(ValidationError, match="Outside weather window"):
        profiles.Profile(
            denominator="population", exposure={"below": 0}, end_inclusive="2025-01-31"
        )


@accepted
def test_official_population_housing_and_one_fixed_denominator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    monkeypatch.setattr(profiles, "REQUEST_END", "2026-11-30")
    info = store.research_status()
    assert info["first"] == "2025-01-01" and info["last"] == "2025-12-31"
    assert info["published"] == "2026-10-29" and info["count"] == 612
    assert refresh.verify()["B25032_controls"] == 18
    raw = store.annual_snapshot()[0].parent / "raw"
    row = next(
        line
        for line in (raw / refresh.filename("B25001")).read_text().splitlines()
        if line.startswith("1600000US3651000|")
    )
    _, total, moe = row.split("|")
    for year, requests in [(2025, 100), (2026, 107)]:
        q = profiles.Profile(
            citywide=True,
            metrics=list(MEASURES),
            denominator="housing_units",
            start=f"{year}-01-01",
            end_inclusive=f"{year}-01-31",
        )
        assert len(q.study().days) == 31 and q.study().requests().group_by == ["day"]
        answer = profiles.analyze(q, "A1", {("", date(year, 1, 3)): requests})
        values = answer.rows[0].metrics
        assert (values["housing_units"], values["housing_units_moe"]) == (int(total), int(moe))
        assert values["population"] > 0 and values["population_moe"] is None
        assert values["rate"] == pytest.approx(1000 * requests / int(total))
        assert values["renter_share"] == pytest.approx(
            100 * values["renter_occupied"] / values["occupied"]
        )
        assert answer.vintage == "acs1_2025" and "2025 one-year" in answer.public()["ACS"]
        assert "2025 dollars" in answer.definitions["rent"].label
        assert "2025 dollars" in answer.definitions["income"].label
    legacy = profiles.analyze(
        profiles.Profile(citywide=True, metrics=["rent"], vintage="acs5_2024"), "A2", None
    )
    assert "2024 dollars" in legacy.definitions["rent"].label
    assert legacy.vintage == "acs5_2024" and "2020–2024" in legacy.public()["ACS"]


@accepted
def test_interruption_recovery_immutable_editions_and_rollback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    raw = store.annual_snapshot()[0].parent / "raw"
    samples = {name: (raw / name).read_bytes() for name in refresh.SOURCES}
    # This test works exclusively in an isolated temporary store: two mocked Census
    # releases (the second has a synthetic revision), followed by a corrupted candidate.
    monkeypatch.setattr(store, "ANNUAL_ROOT", tmp_path)
    info = {
        "batch": "1" * 64,
        "changed": True,
        "files": {n: ["mock", len(data)] for n, data in samples.items()},
    }
    calls = Counter()
    monkeypatch.setattr(refresh, "probe", lambda _: info)

    def handle(request: httpx.Request) -> httpx.Response:
        name = request.url.path.split("/")[-1]
        calls[name] += 1
        if sum(calls.values()) == 4:
            raise RuntimeError("simulated interruption")
        return httpx.Response(200, content=samples[name], headers={"Last-Modified": "mock"})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(RuntimeError, match="interruption"):
            refresh.refresh(client, info)
        assert refresh.pointer()["current"] is None
        refresh.refresh(client, info)
        assert sum(calls.values()) == len(samples) + 1
        original = refresh.pointer()["current"]
        previous_sha = store.annual_snapshot()[1]["sqlite_sha256"]
        refresh.refresh(client, {**info, "changed": False})
        assert sum(calls.values()) == len(samples) + 1
        with pytest.raises(ValueError, match="No earlier"):
            refresh.run("rollback")
        name = refresh.filename("B25064")
        contents = samples[name].decode().splitlines()
        geo, old, moe = contents[-1].split("|")
        contents[-1] = f"{geo}|{int(old) + 1}|{moe}"
        samples[name] = ("\n".join(contents) + "\n").encode()
        info["files"][name] = ["mock", len(samples[name])]
        info["batch"] = "2" * 64
        refresh.refresh(client, info)
        successor = refresh.pointer()["current"]
        assert store.annual_snapshot()[1]["sqlite_sha256"] != previous_sha
        refresh.run("rollback")
        assert refresh.pointer()["current"] == original
        assert store.annual_snapshot()[1]["sqlite_sha256"] == previous_sha
        path, _ = store.annual_snapshot(successor)
        path.write_bytes(b"corruption")
        with pytest.raises(ValueError, match="Invalid ACS"):
            refresh.activate(successor)
        assert refresh.pointer()["current"] == original
        assert store.annual_snapshot()[1]["sqlite_sha256"] == previous_sha
        assert json.loads((tmp_path / "accepted.json").read_text())["previous"] == successor
