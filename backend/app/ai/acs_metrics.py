"""Reviewed projections of ACS five- and one-year Detailed Tables, not model SQL."""

import math
from collections.abc import Iterable
from dataclasses import dataclass

from backend.app.schemas.query import Parameters

Scalar = int | float | None
Cells = dict[str, Scalar]
Estimate = tuple[Scalar, Scalar]
PEOPLE = "Total population"
UNITS = "Housing units"
OCCUPIED = "Occupied housing units"
CASH = "Renter-occupied housing units paying cash rent"


class Definition(Parameters):
    label: str
    unit: str
    universe: str
    source: str


@dataclass(frozen=True)
class Measure:
    label: str
    table: str
    universe: str
    lines: tuple[int, ...] = (1,)
    base: tuple[int, ...] = ()
    unit: str = "units"

    @property
    def median(self) -> bool:
        return self.table in {"B19013", "B25064"}

    def ids(self, lines: tuple[int, ...]) -> list[str]:
        return [f"{self.table}_{n:03}" for n in lines]

    def definition(self) -> Definition:
        source = " + ".join(self.ids(self.lines))
        if self.base:
            source = f"100 × ({source}) / ({' + '.join(self.ids(self.base))})"
        return Definition(
            label=self.label,
            unit="%" if self.base else self.unit,
            universe=self.universe,
            source=source,
        )


def share(label: str, table: str, universe: str, *lines: int) -> Measure:
    return Measure(label, table, universe, lines, (1,))


MEASURES = {
    "population": Measure("Residents", "B01003", PEOPLE, unit="people"),
    "housing_units": Measure("Housing units", "B25001", UNITS),
    "occupied": Measure("Occupied units", "B25002", UNITS, (2,)),
    "vacant": Measure("Vacant units", "B25002", UNITS, (3,)),
    "renter_occupied": Measure("Renter-occupied units", "B25003", OCCUPIED, (3,)),
    "owner_occupied": Measure("Owner-occupied units", "B25003", OCCUPIED, (2,)),
    "income": Measure(
        "Median household income in the past 12 months (2024 dollars)",
        "B19013",
        "Households",
        unit="USD/year",
    ),
    "rent": Measure(
        "Median gross rent incl. applicable utilities and fuels (2024 dollars)",
        "B25064",
        CASH,
        unit="USD/month",
    ),
    "vacant_share": share("Vacant", "B25002", UNITS, 3),
    "renter_share": share("Renter-occupied", "B25003", OCCUPIED, 3),
    "owner_share": share("Owner-occupied", "B25003", OCCUPIED, 2),
    "older_share": share("Built before 1960", "B25034", UNITS, 9, 10, 11),
    "multifamily_share": share("In structures of 2+ units", "B25024", UNITS, *range(4, 10)),
    "burden_share": Measure(
        "Gross rent ≥30% of household income",
        "B25070",
        "Renter-occupied housing units, ratio computed",
        (7, 8, 9, 10),
        tuple(range(2, 11)),
    ),
    "severe_burden_share": Measure(
        "Gross rent ≥50% of household income",
        "B25070",
        "Renter-occupied housing units, ratio computed",
        (10,),
        tuple(range(2, 11)),
    ),
    "male_share": share("Male", "B01001", PEOPLE, 2),
    "female_share": share("Female", "B01001", PEOPLE, 26),
    "under18_share": share("Under 18", "B01001", PEOPLE, *range(3, 7), *range(27, 31)),
    "working_age_share": share("Age 18–64", "B01001", PEOPLE, *range(7, 20), *range(31, 44)),
    "senior_share": share("Age 65+", "B01001", PEOPLE, *range(20, 26), *range(44, 50)),
}
GROUPS = {
    "tenure": ["owner_share", "renter_share"],
    "population_age": ["under18_share", "working_age_share", "senior_share"],
    "sex": ["male_share", "female_share"],
}
# All group members are mutually exclusive. The denominator is the published total,
# never just the displayed classes. Units in structure counts UNITS, not buildings.
for group, table, universe, buckets in [
    (
        "age",
        "B25034",
        UNITS,
        [
            ("pre1940", "Built through 1939", (11,)),
            ("1940_59", "Built 1940–59", (9, 10)),
            ("1960_79", "Built 1960–79", (7, 8)),
            ("1980_99", "Built 1980–99", (5, 6)),
            ("2000_19", "Built 2000–19", (3, 4)),
            ("2020_plus", "Built since 2020", (2,)),
        ],
    ),
    (
        "structure",
        "B25024",
        UNITS,
        [
            ("single", "1 unit", (2, 3)),
            ("2_4", "2–4 units", (4, 5)),
            ("5_19", "5–19 units", (6, 7)),
            ("20_49", "20–49 units", (8,)),
            ("50_plus", "50+ units", (9,)),
            ("other", "Mobile home, boat, RV, etc.", (10, 11)),
        ],
    ),
    (
        "fuel",
        "B25040",
        OCCUPIED,
        [
            ("gas", "Utility gas", (2,)),
            ("bottled", "Bottled or tank gas", (3,)),
            ("electric", "Electricity", (4,)),
            ("oil", "Fuel oil, kerosene, etc.", (5,)),
            ("other", "Coal, wood, solar or other fuel", (6, 7, 8, 9)),
            ("none", "No fuel", (10,)),
        ],
    ),
]:
    GROUPS[group] = []
    for slug, label, lines in buckets:
        key = f"{group}_{slug}"
        GROUPS[group].append(key)
        MEASURES[key] = share(label, table, universe, *lines)

PROFILE_CATALOG = {
    "source": "US Census Bureau ACS 2020–2024 five-year Detailed Tables; survey estimates "
    "with margins of error at 90% confidence, not exact counts",
    "grain": "period × geography × measure; NYC place, five counties, all tracts (local only)",
    "operations": [
        "profiles: estimates, shares, normalization, ranks, weather strata, association"
    ],
    "dimensions": "citywide, boroughs, districts for CDTA context only; "
    "dates/categories/agencies apply to requests only",
    "metrics": {k: v.label for k, v in MEASURES.items()},
    "compositions_pct": GROUPS,
    "universes": "population/sex/population_age: people; age/structure/vacancy: all housing units; "
    "tenure/fuel: occupied units; income: households; rent: renter units paying cash; "
    "burden: those with computed rent/income ratio",
    "relationships": {
        "nyc311": "city or borough counts divided by published baseline; never district/CDTA",
        "ghcnd": "one daily estimate per area; select days then collapse before comparing areas",
    },
    "limits": "No tract complaint outputs. CDTA approximates, does not equal Community District. "
    "Never sum/average medians. Historical rent is not a listing. No causal or significance tests.",
}


ANNUAL_CATALOG = {
    **PROFILE_CATALOG,
    "source": "US Census Bureau ACS 2025 one-year Detailed Tables, released 2026-10-29; "
    "survey estimates with margins of error at 90% confidence, not exact counts",
    "grain": "one survey year × geography × measure; NYC place and five counties only",
    "dimensions": "citywide or boroughs; dates/categories/agencies apply to 311 only",
    "metrics": {k: v.label.replace("2024 dollars", "2025 dollars") for k, v in MEASURES.items()},
    "limits": "Profile vintage auto: use acs1_2025 for city/borough and acs5_2024 for CDTA. "
    "For comparisons keep one fixed survey baseline; no 2026 estimate or one-year tracts. "
    "Never sum/average medians. Gross rent is historical, not a current listing.",
}


def combine(values: Iterable[Estimate]) -> Estimate:
    """ACS approximation for sums (disjoint cells); a missing MOE is not zero."""
    pairs = list(values)
    if not pairs or any(v is None for v, _ in pairs):
        return None, None
    if len(pairs) == 1:
        return pairs[0]
    moe = None if any(m is None for _, m in pairs) else math.hypot(*(m for _, m in pairs))
    return sum(v for v, _ in pairs), moe


def proportion(part: Estimate, total: Estimate) -> Estimate:
    """Subset formula, falling back to ACS ratio formula for a negative radicand."""
    n, mn = part
    d, md = total
    if n is None or not d:
        return None, None
    if not 0 <= n <= d:
        from backend.app.ai.semantic import Unverified

        raise Unverified
    p = n / d
    if mn is None or md is None:
        return 100 * p, None
    term = (p * md) ** 2
    variance = mn**2 - term
    if variance < 0:
        variance = mn**2 + term
    return 100 * p, 100 * math.sqrt(variance) / d


def project(data: dict[str, dict[str, Estimate]], keys: list[str]) -> Cells:
    """One geography only. Never impute a missing tract or pool tract medians."""
    result: Cells = {}
    for key in keys:
        m = MEASURES[key]
        if m.median and (len(data) != 1 or len(next(iter(data))) == 11):
            from backend.app.ai.semantic import Unverified

            raise Unverified
        estimate = combine(row[v] for row in data.values() for v in m.ids(m.lines))
        if m.base:
            base = combine(row[v] for row in data.values() for v in m.ids(m.base))
            result[key + "_num"], result[key + "_base"] = estimate[0], base[0]
            estimate = proportion(estimate, base)
        result[key], result[key + "_moe"] = estimate
    return result
