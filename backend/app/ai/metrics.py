"""Resolve a citation to a typed measurement, never by searching for its numeric value."""

from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Literal

from backend.app.ai.contracts import Dates
from backend.app.ai.meaning import window
from backend.app.ai.semantic import (
    TIME,
    Contrast,
    InvalidAction,
    Query,
    Row,
    Table,
    lookup,
    next_bucket,
    unrounded,
)


@dataclass(frozen=True)
class Population:
    dates: Dates
    boroughs: tuple[str, ...]
    categories: tuple[str, ...]
    exclude: tuple[str, ...]
    agencies: tuple[str, ...]
    districts: tuple[int, ...]
    axes: tuple[tuple[str, str], ...]
    regular_boards: bool

    def facet(self, key: str) -> tuple:
        value = dict(self.axes).get(key)
        if value is not None:
            return (value,)
        field = {"category": "categories", "agency": "agencies"}.get(key, key + "s")
        return getattr(self, field, ())

    def cohort(self) -> tuple:
        """Identity apart from time. Include group labels, not only query predicates."""
        return (
            self.facet("borough"),
            self.facet("category"),
            self.facet("agency"),
            tuple(map(str, self.facet("district"))),
            self.facet("weekday"),
            self.exclude,
            self.regular_boards,
        )


@dataclass(frozen=True)
class Metric:
    edition: str
    ref: str
    name: str
    value: float
    unit: Literal[
        "requests", "percent", "pp", "hours", "days", "rank", "places", "ratio", "requests/day"
    ]
    kind: str
    scope: Population
    base: Population | None = None
    numerator: float | None = None
    denominator: float | None = None
    ranking: str | None = None
    before: Population | None = None
    after: Population | None = None
    inputs: tuple[str, ...] = ()
    origin: Literal["aggregate", "derived"] = "aggregate"
    subject_metric: str = "count"

    @property
    def row(self) -> str:
        return self.ref.rsplit(".", 1)[0]


# Meaning is a property of (operation, column), not of a column or suffix alone.
TYPES = {
    "before_share": ("share", "percent"),
    "share": ("share", "percent"),
    "closed_percent": ("rate", "percent"),
    "daily": ("rate", "requests/day"),
    "rank": ("rank", "rank"),
    "before_rank": ("rank", "rank"),
    "rank_delta": ("rank_movement", "places"),
    "share_delta": ("point_change", "pp"),
    "change": ("relative_change", "percent"),
    "ratio": ("ratio", "ratio"),
    "delta": ("difference", "requests"),
    "net": ("difference", "requests"),
    "contribution": ("contribution", "percent"),
    "days": ("duration", "days"),
    **{k: ("duration", "hours") for k in ("hours", "p25", "p75")},
}
PAIRED = {"change", "delta", "net", "contribution", "share_delta", "rank_delta", "ratio"}


def population(q: Query, labels: list[str], dates: Dates, *, base: bool = False) -> Population:
    dims = q.group_by[: len(labels)]
    axes = tuple(zip(dims, labels, strict=True))
    for grain, first in axes:
        if grain in TIME:
            last = (next_bucket(first, grain) - timedelta(days=1)).isoformat()
            if max(first, dates.start) <= min(last, dates.end_inclusive):
                dates = Dates(
                    start=max(first, dates.start), end_inclusive=min(last, dates.end_inclusive)
                )
    return Population(
        dates,
        tuple(sorted(q.boroughs)),
        () if base and q.all_categories_base else tuple(sorted(q.categories)),
        tuple(sorted(q.exclude)),
        tuple(sorted(q.agencies)),
        tuple(sorted(q.districts)),
        axes,
        "district" in q.group_by,
    )


def resolve(tables: list[Table], ref: str) -> Metric:
    rid, key = ref.rsplit(".", 1)
    if "." in rid:
        t, r = lookup(tables, rid)
        if key not in Row.model_fields or key == "labels":
            raise InvalidAction("Use a metric column.")
        value = getattr(r, key)
    else:
        t = next((t for t in tables if t.id == rid), None)
        if not t or key not in {
            "total",
            "before_total",
            "net",
            "change",
            "selected_share",
            "weekday_daily",
            "weekend_daily",
        }:
            raise InvalidAction("Use a table total or a row metric.")
        r = Row()
        value = getattr(t, key)
    if value is None:
        raise InvalidAction("A cited cell is null; omit that value")
    if t.contrast:
        a, b = operands(t.contrast, tables)
        if key in {"before", "after"}:
            operand = a if key == "before" else b
            return replace(operand, ref=ref, inputs=(operand.ref,), origin="derived")
        before = unrounded(lookup(tables, t.contrast.before)[1], t.contrast.metric)
        after = unrounded(lookup(tables, t.contrast.after)[1], t.contrast.metric)
        kind, unit = TYPES[key]
        if key == "delta":
            kind, unit = ("point_change", "pp") if a.unit == "percent" else ("difference", a.unit)
        return Metric(
            t.edition,
            ref,
            key,
            value,
            unit,
            kind,
            b.scope,
            base=b.base,
            before=a.scope,
            after=b.scope,
            numerator=after - before if key == "change" else after,
            denominator=before if key in {"change", "ratio"} else None,
            inputs=(a.ref, b.ref),
            origin="derived",
            subject_metric=t.contrast.metric,
        )
    q = t.query
    if not q:
        raise InvalidAction("Missing aggregate scope.")
    old = key.startswith("before")
    when = q.baseline if old and q.baseline else window(q)
    labels = r.labels[:-1] if key in {"net", "before_base", "base"} else r.labels
    scope = population(q, labels, when, base=rid != t.id and key in {"net", "before_base", "base"})
    prefix = population(q, r.labels[:-1], when, base=True)
    kind, unit = TYPES.get(key, ("count", "requests"))
    m = Metric(t.edition, ref, key, value, unit, kind, scope)
    if key in {"daily_delta", "hours_delta", "closed_percent_delta"}:
        measure = key.removesuffix("_delta")
        pos = int(rid.partition(".")[2])
        if pos < 2 or r.delta is None or q.baseline:
            raise InvalidAction("Missing adjacent observation")
        earlier = t.rows[pos - 2]
        unit = TYPES[measure][1]
        return replace(
            m,
            before=population(q, earlier.labels, window(q)),
            after=scope,
            unit="pp" if unit == "percent" else unit,
            kind="point_change" if unit == "percent" else "difference",
            subject_metric=measure,
            origin="derived",
            inputs=(f"{t.id}.{pos - 1}.{measure}", rid + "." + measure),
        )
    if key in {"weekday_daily", "weekend_daily"}:
        weekend = key == "weekend_daily"
        n, days = t.daily_pool(weekend)
        cohort = replace(scope, axes=(("weekday", key.removesuffix("_daily")),))
        return replace(
            m,
            scope=cohort,
            base=cohort,
            unit="requests/day",
            kind="rate",
            numerator=n,
            denominator=days,
            inputs=tuple(
                f"{t.id}.{i}.count"
                for i, row in enumerate(t.rows, 1)
                if (row.labels[0] in {"Saturday", "Sunday"}) == weekend
            ),
            origin="derived",
            subject_metric="daily",
        )
    if key == "selected_share":
        return replace(
            m,
            kind="share",
            unit="percent",
            base=prefix,
            numerator=t.total,
            denominator=t.rows[0].base,
            origin="derived",
            inputs=(f"{t.id}.total", f"{t.id}.1.base"),
        )
    if kind in {"share", "rank"}:
        n, d = (r.before, r.before_base) if old else (r.count, r.base)
        return replace(
            m,
            base=prefix,
            numerator=n,
            denominator=d,
            ranking="count descending; competition" if kind == "rank" else None,
            inputs=(
                rid + (".before" if old else ".count"),
                rid + (".before_base" if old else ".base"),
            ),
            origin="derived",
        )
    if kind == "rate":
        closed = key == "closed_percent"
        return replace(
            m,
            base=scope,
            numerator=r.closed if closed else r.count,
            denominator=r.count if closed else r.days,
            inputs=(rid + ".closed", rid + ".count") if closed else (rid + ".count", rid + ".days"),
            origin="derived",
        )
    if key in {"net", "change"} and rid == t.id:
        if not q.baseline:
            raise InvalidAction("An overall change requires two complete windows.")
        return replace(
            m,
            before=population(q, [], q.baseline),
            after=scope,
            numerator=t.net if key == "change" else None,
            denominator=t.before_total if key == "change" else None,
            origin="derived",
            inputs=(rid + ".before_total", rid + ".total"),
        )
    if key in PAIRED:
        measure = {"share_delta": "share", "rank_delta": "rank", "net": "base"}.get(key, "count")
        if q.baseline:
            prior = population(q, labels, q.baseline, base=key == "net")
            source = rid + ".before" + ("" if measure == "count" else "_" + measure)
            previous = r.before
        else:
            pos = int(rid.partition(".")[2])
            if pos < 2:
                raise InvalidAction("No preceding observation.")
            earlier = t.rows[pos - 2]
            prior = population(q, earlier.labels, window(q))
            previous = earlier.count
            source = f"{t.id}.{pos - 1}.count"
        inputs = (source, rid + "." + measure)
        if key == "contribution":
            inputs = (rid + ".delta", rid + ".net")
        return replace(
            m,
            before=prior,
            after=scope,
            inputs=inputs,
            origin="derived",
            subject_metric=measure,
            base=prefix if key in {"share_delta", "rank_delta", "contribution"} else None,
            numerator={"change": r.delta, "ratio": r.count, "contribution": r.delta}.get(key),
            denominator=r.net
            if key == "contribution"
            else previous
            if key in {"change", "ratio"}
            else None,
            ranking="prior minus current" if key == "rank_delta" else None,
        )
    return m


def check_series(a: Metric, b: Metric) -> None:
    if a.scope.cohort() != b.scope.cohort():
        raise InvalidAction("For a time change, compare the same subgroup in both windows.")
    if a.base and b.base and a.base.cohort() != b.base.cohort():
        raise InvalidAction("Keep the same denominator definition on both sides of a trend.")


def operands(action: Contrast, tables: list[Table]) -> tuple[Metric, Metric]:
    # Contrast rows have no level columns; reject before following any links.
    for rid in (action.before, action.after):
        if not lookup(tables, rid)[0].query:
            raise InvalidAction("Use original aggregate rows for a contrast.")
    a = resolve(tables, action.before + "." + action.metric)
    b = resolve(tables, action.after + "." + action.metric)
    if a.edition != b.edition:
        raise InvalidAction("Cannot compare across dataset editions.")
    return a, b
