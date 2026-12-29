"""Aggregate-only HPD operations. No row-level linkage to complaints or Census data."""

from typing import Annotated, Literal, Self

from pydantic import Field, StrictInt, model_validator
from sqlalchemy import Connection

from backend.app.ai import profiles, semantic
from backend.app.ai.acs_geography import cdta_for_district
from backend.app.ai.acs_metrics import MEASURES, Cells
from backend.app.ai.associations import FIT_NOTE, association
from backend.app.ai.contracts import Dates
from backend.app.ai.housing_catalog import CLASSES, END, LAST, ORDERS, START
from backend.app.ai.semantic import MAX_ROWS, InvalidAction, Query, Table, Unverified
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from backend.app.schemas.query import Parameters

Axis = Literal[
    "borough", "district", "class", "status", "detail", "month", "category", "order", "notice"
]
Key = tuple[str, str | None]
Counts = dict[Key, int]
SHARES = tuple(k for k, v in MEASURES.items() if v.base)
RATES = {
    "population": "per_1000_people",
    "housing_units": "per_1000_units",
    "occupied": "per_1000_occupied",
    "renter_occupied": "per_1000_renter",
}


class Housing(Dates):
    start: str = START
    end_inclusive: str = END
    boroughs: list[Literal[*BOROUGHS]] = []
    districts: list[StrictInt] = []
    group_by: list[Axis] = Field(default=[], max_length=2)
    classes: list[Literal[*CLASSES]] = []
    categories: list[Annotated[str, Field(max_length=90)]] = []
    orders: list[Annotated[str, Field(pattern=r"^[0-9]{1,4}[A-Z]?$")]] = []
    conditions: list[Literal[*ORDERS]] = []
    status: Literal["Open", "Close"] | None = None
    notice: Literal["Original", "Reissued"] | None = None
    compare_311: list[str] = []
    request_agencies: list[str] = []
    associate: Literal[*SHARES, "requests", "requests_per_1000_units"] | None = None
    denominator: profiles.Denominator | None = None
    context_metric: Literal[*SHARES] | None = None
    top: StrictInt | None = Field(None, ge=1, le=MAX_ROWS)

    @property
    def area(self) -> str | None:
        return (
            self.group_by[0]
            if self.group_by and self.group_by[0] in ("borough", "district")
            else None
        )

    @property
    def split(self) -> str | None:
        return self.group_by[-1] if len(self.group_by) > int(bool(self.area)) else None

    @property
    def areas(self) -> list[str]:
        if self.area == "district" or self.districts:
            return [
                str(d)
                for d in (
                    self.districts
                    or [
                        d
                        for d, (b, _) in DISTRICTS.items()
                        if not self.boroughs or b in self.boroughs
                    ]
                )
            ]
        if self.area == "borough" or self.boroughs:
            return self.boroughs or list(BOROUGHS)
        return ["NYC"]

    @property
    def survey(self) -> profiles.Vintage | None:
        if self.area == "district" or self.districts:
            return "acs5_2024" if self.context_metric else None
        return profiles.Profile(metrics=["housing_units"]).dataset

    @property
    def axes(self) -> tuple[str, str] | None:
        if self.context_metric:
            return "context_pct", "per_100_buildings"
        if self.associate in SHARES:
            x = "pre_1960_pct" if self.associate == "older_share" else "acs_pct"
            return x, RATES[self.denominator or "housing_units"]
        if self.associate:
            return (
                self.associate,
                "violations" if self.associate == "requests" else "per_1000_units",
            )
        return None

    @model_validator(mode="after")
    def valid(self) -> Self:
        Query(
            start=self.start,
            end_inclusive=self.end_inclusive,
            boroughs=self.boroughs,
            districts=self.districts,
            categories=self.compare_311,
            agencies=self.request_agencies,
        )
        if self.request_agencies and not self.compare_311:
            raise ValueError("Specify 311 categories with request_agencies")
        if not START <= self.start <= self.end_inclusive <= LAST:
            raise ValueError("Outside HPD issuance window")
        if any(
            len(set(xs)) != len(xs)
            for xs in (self.group_by, self.conditions, self.orders, self.categories, self.classes)
        ):
            raise ValueError("Duplicate dimension or selection")
        if sum(bool(xs) for xs in (self.conditions, self.categories, self.orders)) > 1:
            raise ValueError("Choose one HPD selector: conditions, categories or orders")
        if len(self.group_by) == 2 and (not self.area or self.split in ("borough", "district")):
            raise ValueError("Use one area then one HPD breakdown")
        if self.districts and self.area == "borough":
            raise ValueError("Use district grouping, never a partial borough denominator")
        if not self.area:
            if len(self.districts) > 1:
                self.group_by.insert(0, "district")
            elif not self.districts and len(self.boroughs) > 1:
                self.group_by.insert(0, "borough")
        if self.top and self.split not in ("category", "order", "detail"):
            raise ValueError("HPD top only for category, order or detail")
        if self.compare_311 and self.split not in (None, "month"):
            raise ValueError("Compare 311 by area or month, not by HPD dimensions")
        if self.denominator and (self.area == "district" or self.districts):
            raise ValueError("No district ACS rates. Use boroughs or district context_metric.")
        if self.context_metric and (self.group_by != ["district"] or self.associate):
            raise ValueError("Use group_by:[district] and context_metric without associate.")
        if self.associate:
            if self.area != "borough" or self.split or len(self.areas) < 3:
                raise ValueError("HPD association requires three or more distinct boroughs")
            if self.associate not in SHARES:
                if not self.compare_311:
                    raise ValueError("Specify 311 categories for association")
                if self.denominator:
                    raise ValueError("Use requests or requests_per_1000_units alone for 311.")
        return self


class HousingRow(Parameters):
    label: str
    borough: Literal[*BOROUGHS] | None
    district: int | None
    group: str | None
    metrics: Cells
    context_label: str | None = None


class HousingResult(Parameters):
    id: str
    edition_sha256: str
    observed_at: str
    survey_sha256: str | None = None
    survey: profiles.Vintage | None = None
    query: Housing
    rows: list[HousingRow] = []
    notes: list[str] = []

    def ranks(self) -> dict:
        # The table uses administrative order, not rank order. Keep ties explicit.
        areas = [r for r in self.rows if r.borough and not r.district]
        if len(areas) < 2 or any(r.metrics.get("rate_rank") is None for r in areas):
            return {}
        # Explicit request ranks avoid reusing violation ranks for a different source.
        request_ranks = {}
        for metric in ("requests", "requests_per_1000_units"):
            if all(r.metrics.get(metric) is not None for r in areas):
                request_ranks[metric] = [
                    (r.borough, 1 + sum(a.metrics[metric] > r.metrics[metric] for a in areas))
                    for r in sorted(areas, key=lambda a: -a.metrics[metric])
                ]
        return {
            "311_ranks": request_ranks,
            "unchanged": all(r.metrics["raw_rank"] == r.metrics["rate_rank"] for r in areas),
            **{
                k: [(r.borough, r.metrics[k]) for r in sorted(areas, key=lambda a: a.metrics[k])]
                for k in ("raw_rank", "rate_rank")
            },
        }

    def public(self) -> dict:
        # Positive projection: query selectors have already been checked against the dictionary.
        q = self.query
        panel = {}
        if q.axes:
            x, y = q.axes
            panel = {
                "x": x,
                "y": y,
                "result": "pearson and spearman use x vs y. residual = observed y minus "
                "the fitted y, in the SAME units as y. Cite residuals with those units.",
            }
            if q.associate in SHARES:
                panel.update(raw_y="violations", units_y="per_1000_units")
            if q.context_metric:
                panel["context"] = (
                    "New district fit, different denominator and geography from boroughs. "
                    "State CDTA boundaries approximate, rates per 100 active HPD buildings."
                )
            signed = [
                (i, r.metrics["residual"])
                for i, r in enumerate(self.rows, 1)
                if r.metrics.get("residual") is not None
            ]
            for key, op in (("highest_residual", max), ("lowest_residual", min)):
                if signed:
                    extreme = op(value for _, value in signed)
                    panel[key] = [f"{self.id}.{i}" for i, v in signed if v == extreme]
        return {
            "id": self.id,
            **({"ACS": profiles.SURVEY[self.survey]} if self.survey else {}),
            **({"association": panel} if panel else {}),
            **({"selected_rate": RATES[q.denominator]} if q.denominator else {}),
            "query": self.query.model_dump(exclude_defaults=True),
            "issuance": [self.query.start, self.query.end_inclusive],
            "row_scope": {
                "axes": self.query.group_by,
                "violations": "count within this row label only",
                **{
                    rate: f"all selected violations per 1000 {MEASURES[base].label}"
                    for base, rate in RATES.items()
                    if any(rate in r.metrics for r in self.rows)
                },
                "per_100_buildings": "matched violations per 100 active HPD buildings",
                **(
                    {
                        "base": "total violations in the same area over all split groups, "
                        "before ranking. Use base for the whole area-period, not row 1."
                    }
                    if self.query.split
                    else {}
                ),
                "limits": "Separate time and location projections do not show trends "
                "within a location. For that use [borough,month].",
            },
            "status_observed": self.observed_at[:10],
            **({"count_vs_per_1000_units": ranks} if (ranks := self.ranks()) else {}),
            "notes": self.notes,
            **self.public_rows(),
        }

    def public_rows(self) -> dict:
        rows = []
        for i, row in enumerate(self.rows, 1):
            metrics = row.metrics
            if self.query.context_metric and row.district:
                # Keep the geographic key and source bases. The local evidence
                # inspector retains the full inventory and all other measures.
                metrics = {
                    k: metrics.get(k)
                    for k in (
                        "violations",
                        "matched_violations",
                        "covered",
                        "per_100_buildings",
                        "requests",
                        "context_pct",
                        "residual",
                        "residual_rank",
                    )
                }
            rows.append(
                {
                    "row": f"{self.id}.{i}",
                    "label": row.label,
                    **({"CDTA": row.context_label} if row.context_label else {}),
                    **{
                        k: round(v, 6) if isinstance(v, float) and abs(v) >= 1e-6 else v
                        for k, v in metrics.items()
                        if v is not None
                    },
                }
            )
        if self.query.context_metric and len(rows) > 12:
            # Preserve original citation IDs. Highlight extremes, retain the
            # whole comparison on a common set of compact, explicit columns.
            ordered = sorted((r for r in rows if "residual" in r), key=lambda r: r["residual_rank"])
            if len(ordered) > 10:
                highlights = [*ordered[:4], *ordered[-4:], rows[-1]]
                other = [r for r in rows if r not in highlights]
                keys = list(dict.fromkeys(k for r in other for k in r))
                return {
                    "rows": highlights,
                    "remaining_areas": {
                        "columns": keys,
                        "rows": [[r.get(k) for k in keys] for r in other],
                    },
                }
        return {"rows": rows}


def counts(c: Connection, q: Housing) -> Counts:
    """Reuse the verified 311 algebra, never fetch IDs or duplicate the source facts."""
    if not q.compare_311:
        raise InvalidAction("Specify which 311 categories to compare.")
    axes = ([q.area] if q.area else []) + (["month"] if q.split == "month" else [])
    query = Query(
        start=q.start,
        end_inclusive=q.end_inclusive,
        boroughs=q.boroughs,
        districts=q.districts,
        categories=q.compare_311,
        agencies=q.request_agencies,
        group_by=axes,
    )
    table = Table(id="aggregate", query=query)
    rows = semantic.collect(c, query, table)
    if table.coverage != "complete":
        raise InvalidAction("Use complete common dates for 311 and HPD.")
    result = {}
    for row in rows:
        area = row.labels[0] if q.area else q.areas[0]
        if area == "Unspecified" and q.area == "borough":
            continue
        month = row.labels[-1][:7] if q.split == "month" else None
        key = area, month
        if key in result or area not in q.areas or row.count is None or row.count < 0:
            raise Unverified
        result[key] = row.count
    return result


def rate(n: int, base: float | None, scale: int) -> float | None:
    return scale * n / base if base is not None and base > 0 else None


def add_requests(result: HousingResult, totals: Counts) -> None:
    used = set()
    for row in result.rows:
        pair = str(row.district or row.borough or "NYC"), row.group
        if pair in used:
            raise Unverified
        used.add(pair)
        n = totals.get(pair, 0)
        if type(n) is not int or n < 0:
            raise Unverified
        m = row.metrics
        m["requests"] = n
        if "housing_units" in m:
            m["requests_per_1000_units"] = rate(n, m["housing_units"], 1000)
            m["requests_per_1000_people"] = rate(n, m["population"], 1000)
    if not set(totals) <= used:
        raise Unverified
    result.notes.append(
        "311 requests by creation vs HPD violations by issuance: same period, separate area "
        "aggregates. No complaint linkage. Reporting and inspection selection differ."
    )


def align_batch(result: HousingResult, table: Table) -> bool:
    """Pair already chosen borough aggregates when the planner used two independent tools.

    No assumptions about the relationship between categories. Do not impute missing rows
    in a display table, divide a partial borough by an entire county, or change filters.
    """
    h, q = result.query, table.query
    if (
        not q
        or h.group_by != ["borough"]
        or h.associate
        or h.compare_311
        or q.group_by != ["borough"]
        or not q.categories
        or q.exclude
        or q.districts
        or set(q.boroughs or BOROUGHS) != set(h.areas)
        or q.baseline
        or q.top
        or table.reused
        or table.truncated
        or table.coverage != "complete"
        or (h.start, h.end_inclusive) != (q.start, q.end_inclusive)
    ):
        return False
    rows = [r for r in table.rows if r.labels != ["Unspecified"]]
    if (
        len(rows) != len(h.areas)
        or any(len(r.labels) != 1 or r.count is None or r.count < 0 for r in rows)
        or {r.labels[0] for r in rows} != set(h.areas)
    ):
        return False
    result.query = Housing.model_validate(
        {**h.model_dump(), "compare_311": q.categories, "request_agencies": q.agencies}
    )
    add_requests(result, {(r.labels[0], None): r.count for r in rows})
    return True


def normalize(result: HousingResult, totals: Counts | None) -> None:
    q = result.query
    baselines = {}
    district = q.area == "district" or q.districts
    if not district:
        city = q.areas == ["NYC"]
        keys = ["housing_units", "population"]
        if q.denominator and q.denominator not in keys:
            keys.append(q.denominator)
        if q.associate in SHARES:
            keys.append(q.associate)
        spec = profiles.Profile(metrics=keys, citywide=city, boroughs=[] if city else q.areas)
        try:
            acs = profiles.analyze(spec, "baseline", None)
        except InvalidAction:
            result.notes.append("ACS unavailable: no unit or population rates.")
        else:
            result.survey, result.survey_sha256 = acs.vintage, acs.edition_sha256
            baselines = {r.label: r.metrics for r in acs.rows}
            if len(baselines) != len(acs.rows) or set(baselines) != set(q.areas):
                raise Unverified
            result.notes.append(
                f"All selected violations per 1,000 ACS {profiles.SURVEY[acs.vintage]} "
                "housing units (B25001) or residents (B01003). Fixed denominator, not a 2026 "
                "estimate, annual rate or an at-risk fraction."
            )
    else:
        result.notes.append(
            "HPD inventory board, not CDTA, complaint board, radius or point-in-polygon. "
            "No district ACS rates; unaligned rows excluded."
        )
        if q.context_metric:
            district_context(result)
    if q.denominator in {"renter_occupied", "occupied"}:
        definition = MEASURES[q.denominator].definition()
        result.notes.append(
            f"{RATES[q.denominator]} = all selected violations × 1,000 / {definition.label} "
            f"({definition.source}). Exposure proxy only. Violations are not filtered by tenure."
        )
    for row in result.rows:
        key = str(row.district) if row.district else (row.borough or "NYC")
        m = row.metrics
        if key in baselines:
            a = baselines[key]
            m.update(
                housing_units=a["housing_units"],
                population=a["population"],
                per_1000_units=rate(m["violations"], a["housing_units"], 1000),
                per_1000_people=rate(m["violations"], a["population"], 1000),
            )
            if q.denominator:
                m[q.denominator] = a[q.denominator]
                m[RATES[q.denominator]] = rate(m["violations"], a[q.denominator], 1000)
            if q.associate in SHARES:
                m[q.axes[0]] = a[q.associate]
    if totals is not None:
        add_requests(result, totals)
    if q.area and not q.split and len(q.areas) > 1:
        for k, rank in [("violations", "raw_rank"), ("per_1000_units", "rate_rank")]:
            values = [r.metrics[k] for r in result.rows if r.metrics.get(k) is not None]
            for row in result.rows:
                if (v := row.metrics.get(k)) is not None:
                    row.metrics[rank] = 1 + sum(a > v for a in values)
    if q.axes:
        associate_rows(result)


def associate_rows(result: HousingResult) -> None:
    q = result.query
    x, y = q.axes
    share = q.associate if q.associate in SHARES else q.context_metric
    if share:
        definition = MEASURES[share].definition()
        result.notes.append(
            f"{x}: ACS {definition.label}, % of {definition.universe} ({definition.source})."
        )
    sensitivity = (
        {"raw_": "violations", "units_": "per_1000_units"} if q.associate in SHARES else {}
    )
    summary = association([row.metrics for row in result.rows], x, y, sensitivity=sensitivity)
    result.rows.append(
        HousingRow(
            label="Across districts" if q.context_metric else "Across boroughs",
            borough=None,
            district=None,
            group=None,
            metrics=summary,
        )
    )
    result.notes.append(f"{x} vs {y}. " + FIT_NOTE)
    if summary["pearson"] is None:
        result.notes.append(
            "No correlation: need 3+ complete areas with variation on both axes. "
            "Use available rows for comparison."
        )


def align_profile(result: HousingResult, profile: profiles.ProfileResult) -> bool:
    """Reuse an unambiguous, unfiltered ACS share when an explicit association was sought."""
    h, q = result.query, profile.query
    shares = [k for k in q.keys() if k in SHARES]
    if (
        h.axes
        or h.group_by != ["borough"]
        or len(h.areas) < 3
        or h.compare_311
        or q.denominator
        or q.districts
        or q.citywide
        or len(shares) != 1
        or profile.vintage != result.survey
        or profile.edition_sha256 != result.survey_sha256
        or len(profile.rows) != len(h.areas)
        or len(result.rows) != len(h.areas)
        or {row.borough for row in profile.rows} != set(h.areas)
        or {row.borough for row in result.rows} != set(h.areas)
        or any(row.label != row.borough or shares[0] not in row.metrics for row in profile.rows)
    ):
        return False
    key = shares[0]
    by_area = {row.borough: row.metrics[key] for row in profile.rows}
    result.query = Housing.model_validate({**h.model_dump(), "associate": key})
    for row in result.rows:
        row.metrics[result.query.axes[0]] = by_area[row.borough]
    associate_rows(result)
    return True


def district_context(result: HousingResult) -> None:
    """Match each inventory board to its audited contextual *label*, never its denominator."""
    areas = {}
    for row in result.rows:
        if row.district is None:
            raise Unverified
        if mapping := cdta_for_district(row.district):
            name, _ = mapping
            if name in areas:
                raise Unverified
            areas[name] = row
    if not areas:
        result.notes.append("No verified district to CDTA crosswalk. Use HPD rows only.")
        return
    spec = profiles.Profile(
        metrics=[result.query.context_metric], districts=[r.district for r in areas.values()]
    )
    try:
        acs = profiles.analyze(spec, "context", None)
    except InvalidAction:
        result.notes.append("ACS unavailable. Use HPD rows only.")
        return
    result.survey, result.survey_sha256 = acs.vintage, acs.edition_sha256
    if len(acs.rows) != len(areas) or {r.label for r in acs.rows} != set(areas):
        raise Unverified
    for source in acs.rows:
        target = areas[source.label]
        target.context_label = source.label
        target.metrics["context_pct"] = source.metrics[result.query.context_metric]
    result.notes.append(
        "ACS 2020–2024 whole-tract CDTA context paired to corresponding HPD districts. "
        "Approximate, different boundaries. No neighborhood or building estimates."
    )


def analyze(q: Housing, eid: str, totals: Counts | None = None) -> HousingResult:
    from backend.app.ai.housing_store import aggregate

    if bool(q.compare_311) != (totals is not None):
        raise Unverified
    result = aggregate(q, eid)
    normalize(result, totals)
    return result
