"""Closed joins, missing observations, source roles and executable planner actions."""

import hashlib
import json
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import date
from pathlib import Path

import pytest
from pydantic import ValidationError

from backend.app.ai import acs_geography, housing, profiles
from backend.app.ai.associations import association
from backend.app.ai.decisions import Ask
from backend.app.ai.housing import Housing
from backend.app.ai.semantic import InvalidAction
from backend.app.ai.study_review import check_local_cells, study_text, supported
from tests.test_analyst import agent
from tests.test_analyst import synthetic as synthetic
from tests.test_phase2b import acs as acs
from tests.test_phase2c import store as store


@pytest.fixture
def tenure(acs: Path) -> None:
    with closing(sqlite3.connect(acs)) as db:
        for i, geo in enumerate(profiles.GEOIDS.values(), 1):
            db.execute("INSERT INTO estimates VALUES (?,?,?,?)", (geo, "B25003_003", 5 * i, 2))
        db.commit()
    path = acs.with_suffix(".json")
    receipt = json.loads(path.read_bytes())
    receipt["sqlite_sha256"] = hashlib.sha256(acs.read_bytes()).hexdigest()
    path.write_text(json.dumps(receipt))


def test_association_preserves_ties_nulls_and_constant_axes() -> None:
    rows = [
        {"x": 1, "y": 10, "base": 1},
        {"x": 2, "y": 15, "base": 2},
        {"x": 3, "y": 50, "base": 3},
        {"x": 4, "y": 7, "base": None},
    ]
    summary = association(rows, "x", "y", sensitivity={"other_": "base"})
    assert summary["n"] == 3 and summary["other_spearman"] == 1
    assert [row.get("residual") for row in rows] == [5, -10, 5, None]
    assert [row.get("residual_rank") for row in rows] == [1, 3, 1, None]
    constant = [{"x": 0, "y": i} for i in range(4)]
    assert association(constant, "x", "y") == {"n": 4, "pearson": None, "spearman": None}
    assert all("residual" not in row for row in constant)


def test_normalized_housing_cells_maintain_bases_and_ages(store: Path, tenure: None) -> None:
    q = Housing(
        classes=["C"],
        group_by=["borough"],
        associate="age_pre1940",
        denominator="renter_occupied",
    )
    result = housing.analyze(q, "H1")
    row = result.rows[1].metrics
    assert row["per_1000_units"] == 20 and row["per_1000_renter"] == 200
    assert row["acs_pct"] == 1 and "pre_1960_pct" not in row
    assert result.rows[-1].metrics["n"] == 5
    assert "association" in supported([], housing=[result])
    public = result.public()
    assert public["association"]["y"] == "per_1000_renter"
    assert public["association"]["highest_residual"] == ["H1.2"]
    assert "survey_sha256" not in public and "edition_sha256" not in public
    assert (
        study_text("Pre-1940 share [H1.2.acs_pct].", [], housing=[result])[0]
        == "Pre-1940 share 1%."
    )
    for text in (
        "Pre-1960 share [H1.2.acs_pct]",
        "每千套出租住房 [H1.2.per_1000_units]",
        "Per 1,000 housing units [H1.2.per_1000_renter]",
    ):
        with pytest.raises(InvalidAction):
            check_local_cells(text, [result])
    linked = profiles.analyze(
        profiles.Profile(denominator="renter_occupied"), "A1", {("BRONX", date(2025, 1, 1)): 6}
    )
    assert next(r.metrics["rate"] for r in linked.rows if r.borough == "BRONX") == 600


def test_geography_and_edition_fail_closed(store: Path, acs: Path) -> None:
    panel = housing.analyze(Housing(group_by=["borough"]), "H1")
    share = profiles.analyze(profiles.Profile(metrics=["age_pre1940"]), "A1", None)
    for patch in [
        {"rows": share.rows[:-1]},
        {"rows": [share.rows[0], *share.rows[:-1]]},
        {"vintage": "acs1_2025"},
        {"edition_sha256": "0" * 64},
    ]:
        assert not housing.align_profile(panel, share.model_copy(update=patch))
    ambiguous = profiles.analyze(
        profiles.Profile(metrics=["age_pre1940", "older_share"]), "A2", None
    )
    assert not housing.align_profile(panel, ambiguous)
    share.rows.reverse()
    assert housing.align_profile(panel, share)
    assert panel.rows[1].borough == "BRONX" and panel.rows[1].metrics["acs_pct"] == 1
    assert panel.rows[0].metrics["acs_pct"] == 0.5
    assert not housing.align_profile(panel, share)


@pytest.mark.parametrize(
    "query",
    [
        {"group_by": ["district"], "associate": "age_pre1940"},
        {"group_by": ["district"], "context_metric": "age_pre1940", "denominator": "housing_units"},
        {"group_by": ["district"], "context_metric": "rent"},
        {"group_by": ["borough"], "context_metric": "older_share"},
        {"group_by": ["borough"], "associate": "asking"},
        {"districts": [204], "denominator": "population"},
        {"group_by": ["borough"], "denominator": "rent"},
    ],
)
def test_incompatible_inputs(query: dict) -> None:
    with pytest.raises(ValidationError):
        Housing.model_validate(query)


def test_context_without_denominator_or_missing_row_imputation(
    store: Path, acs: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def mapped(code: int) -> tuple[str, list[str]] | None:
        return ("Test CDTA", ["36005000100", "36005000200"]) if code == 201 else None

    monkeypatch.setattr(acs_geography, "cdta_for_district", mapped)
    monkeypatch.setattr(housing, "cdta_for_district", mapped)
    result = housing.analyze(
        Housing(group_by=["district"], districts=[105, 201], context_metric="older_share"), "H1"
    )
    assert result.rows[1].context_label == "Test CDTA"
    assert "context_pct" not in result.rows[0].metrics
    assert result.rows[-1].metrics == {"n": 1, "pearson": None, "spearman": None}
    assert result.rows[1].metrics["per_100_buildings"] == 100
    assert not any("housing_units" in r.metrics for r in result.rows)
    assert "association" not in supported([], housing=[result])
    assert "36005" not in json.dumps(result.public())


@pytest.mark.anyio
async def test_cross_source_action_returns_calculation_not_plan(
    store: Path, acs: Path, synthetic: Callable
) -> None:
    goals = ["association", "housing", "demographics"]
    service = agent(
        {
            "goals": goals,
            "profiles": [{"metrics": ["older_share"]}],
            "housing": [{"group_by": ["borough"], "classes": ["C"]}],
        },
        {
            "goals": goals,
            "sources": ["H1", "A1"],
            "answer": "The borough correlation is [H1.6.pearson].",
            "visuals": ["H1"],
        },
    )
    reply = await service.run(
        Ask(message="Correlate older housing with Class C HPD violations across boroughs."),
        synthetic,
    )
    assert reply.housing[0].query.associate == "older_share"
    assert reply.execution.timeline[-1]["inputs"] == ["hpd", "acs5_2024", "A1"]
    assert reply.execution.timeline[-1]["rows"] == 6
    assert "association" in reply.execution.completed
    assert "H1.6.pearson" in reply.study_references
