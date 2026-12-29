"""Opt-in, read-only numerical oracle over accepted source files, no external calls."""

import csv
import gzip
import json
import os
from collections import Counter, defaultdict
from collections.abc import Iterator
from pathlib import Path

import numpy as np
import pytest

from backend.app.ai import housing, housing_catalog
from backend.app.local_paths import DATA

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.getenv("CITYQUERY_RESEARCH") != "1" or os.getenv("CITYQUERY_CHECK_PANEL") != "1",
        reason="explicit local source verification required",
    ),
]

COUNTIES = {
    "36005": "BRONX",
    "36047": "BROOKLYN",
    "36061": "MANHATTAN",
    "36081": "QUEENS",
    "36085": "STATEN ISLAND",
}
BOROS = ["", "MANHATTAN", "BRONX", "BROOKLYN", "QUEENS", "STATEN ISLAND"]


def rows(source: str) -> Iterator[dict[str, str]]:
    for path in sorted(housing_catalog.DIRECTORY.glob(f"{source}-*.csv.gz")):
        with gzip.open(path, "rt", encoding="utf-8-sig", newline="") as file:
            yield from csv.DictReader(file)


def survey(path: Path) -> Iterator[tuple[str, dict[str, str]]]:
    with path.open(encoding="utf-8-sig") as file:
        for row in csv.DictReader(file, delimiter="|"):
            yield row["GEO_ID"].split("US")[1], row


def verify_statistics(
    result: housing.HousingResult, xs: list[float], ys: list[float], prefix: str = ""
) -> None:
    summary = result.rows[-1].metrics
    assert summary["n"] == len(xs) == len(ys)

    def ranks(v: list[float]) -> list[float]:
        return [sum(x < t for x in v) + 0.5 * v.count(t) for t in v]

    r = np.corrcoef(xs, ys)[0, 1]
    rho = np.corrcoef(ranks(xs), ranks(ys))[0, 1]
    assert summary[prefix + "pearson"] == round(r, 5)
    assert summary[prefix + "spearman"] == round(rho, 5)
    if not prefix:
        design = np.column_stack([np.ones(len(xs)), xs])
        fit = design @ np.linalg.lstsq(design, ys, rcond=None)[0]
        residuals = np.array(ys) - fit
        for row, gap in zip(result.rows[:-1], residuals, strict=True):
            assert row.metrics["residual"] == pytest.approx(gap, rel=0, abs=1e-9)
            assert row.metrics["residual_rank"] == 1 + (residuals > gap).sum()


def test_class_c_source_panels() -> None:
    # No database, store projection or production calculator supplies expected cells.
    root = DATA / "ai"
    receipt = json.loads((root / "acs1/accepted.json").read_bytes())
    raw = root / "acs1/editions" / receipt["current"]["batch"] / "raw"
    tracts = dict(survey(root / "acs/raw/acsdt5y2024-b25034.dat"))
    by_district = defaultdict(list)
    with (root / "acs-geo/raw/equiv.csv").open() as file:
        for ref in csv.DictReader(file):
            code = ref["cdtacode"]
            borough = ("MN", "BX", "BK", "QN", "SI").index(code[:2]) + 1
            by_district[100 * borough + int(code[2:])].append(tracts[ref["geoid"]])
    units, renters, age = [
        {
            COUNTIES[key]: cells
            for key, cells in survey(raw / f"acsdt1y2025-b{table}.dat")
            if key in COUNTIES
        }
        for table in ("25001", "25003", "25034")
    ]
    active = {}
    for building in rows("kj4p-ruqc"):
        if (
            building["lifecycle"] == "Building"
            and building["recordstatusid"] == "1"
            and building["communityboard"].isdecimal()
        ):
            b = int(building["boroid"])
            active[(b, building["buildingid"])] = b * 100 + int(building["communityboard"])
    inventory = Counter(active.values())
    violations, matched = Counter(), Counter()
    for v in rows("wvxf-dwi5"):
        if v["class"] == "C" and v["novissueddate"].startswith("2025-"):
            b = int(v["boroid"])
            violations[BOROS[b]] += 1
            if district := active.get((b, v["buildingid"])):
                matched[district] += 1
    for key, fields in (("age_pre1940", [11]), ("older_share", [9, 10, 11])):

        def pct(records: list[dict], fields: list[int] = fields) -> float:
            return (
                100
                * sum(int(r[f"B25034_E{k:03}"]) for r in records for k in fields)
                / sum(int(r["B25034_E001"]) for r in records)
            )

        cohort = dict(start="2025-01-01", end_inclusive="2025-12-31", classes=["C"])
        result = housing.analyze(
            housing.Housing(
                **cohort, associate=key, denominator="renter_occupied", group_by=["borough"]
            ),
            "H1",
        )
        assert result.survey == "acs1_2025"
        xs, raw_counts, by_units, by_renters = [], [], [], []
        for row in result.rows[:-1]:
            area = row.borough
            count = violations[area]
            u, rent = int(units[area]["B25001_E001"]), int(renters[area]["B25003_E003"])
            assert row.metrics["violations"] == count
            assert row.metrics["housing_units"] == u and row.metrics["renter_occupied"] == rent
            assert row.metrics["per_1000_renter"] == 1000 * count / rent
            assert row.metrics["per_1000_units"] == 1000 * count / u
            x = pct([age[area]])
            assert row.metrics[
                "pre_1960_pct" if key == "older_share" else "acs_pct"
            ] == pytest.approx(x)
            xs.append(x)
            raw_counts.append(count)
            by_units.append(1000 * count / u)
            by_renters.append(1000 * count / rent)
        verify_statistics(result, xs, raw_counts, "raw_")
        verify_statistics(result, xs, by_units, "units_")
        verify_statistics(result, xs, by_renters)
        print(key, result.rows[-1].metrics)
        context = housing.analyze(
            housing.Housing(**cohort, context_metric=key, group_by=["district"]), "H2"
        )
        assert context.survey == "acs5_2024" and len(context.rows) == 60
        xx, yy = [], []
        for row in context.rows[:-1]:
            d = row.district
            x, y = pct(by_district[d]), 100 * matched[d] / inventory[d]
            assert row.metrics["context_pct"] == pytest.approx(x)
            assert row.metrics["matched_violations"] == matched[d]
            assert row.metrics["covered"] == inventory[d]
            assert row.metrics["per_100_buildings"] == y
            xx.append(x)
            yy.append(y)
        verify_statistics(context, xx, yy)
        print(key, context.rows[-1].metrics)
