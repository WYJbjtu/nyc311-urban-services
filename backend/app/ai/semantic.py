"""A finite aggregate algebra. Only local expressions, never model SQL or identifiers."""

from collections import defaultdict
from datetime import date, timedelta
from itertools import pairwise
from typing import Literal, Self

from pydantic import Field, StrictBool, StrictInt, model_validator
from sqlalchemy import Connection

from backend.app.ai.catalog import AGENCIES, CATEGORIES, COUNT, EDITION, METADATA, RESEARCH
from backend.app.ai.contracts import Dates, Result
from backend.app.ai.registry import dictionary
from backend.app.db.reader import SOURCE
from backend.app.schemas.atlas import Stats
from backend.app.schemas.geography import BOROUGHS, BY_REPORT, DISTRICTS
from backend.app.schemas.query import Parameters
from backend.app.services import atlas, coverage

Dimension = Literal[
    "category", "borough", "district", "agency", "month", "week", "day", "quarter", "weekday"
]
WEEKDAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
TIME = {"month", "week", "day", "quarter"}
MAX_ROWS = 120


class Query(Dates):
    start: str = METADATA["complete"][0]
    end_inclusive: str = METADATA["complete"][1]
    group_by: list[Dimension] = Field(default_factory=list, max_length=3)
    boroughs: list[Literal[*BOROUGHS]] = []
    districts: list[StrictInt] = []
    categories: list[str] = []
    exclude: list[str] = []
    agencies: list[str] = []
    closure: StrictBool = False
    top: StrictInt | None = Field(None, ge=1, le=MAX_ROWS)
    all_categories_base: StrictBool = False
    focus: str | None = Field(None, pattern=r"^E[1-9]\d{0,7}\.[1-9]\d{0,2}$")
    revise: str | None = Field(None, pattern=r"^E[1-9]\d{0,7}$")
    baseline: Dates | None = None
    leaders: StrictInt | None = Field(None, ge=1, le=MAX_ROWS)
    order: (
        Literal["magnitude", "increase", "decline", "count", "share_shift", "rank_shift"] | None
    ) = None

    @model_validator(mode="after")
    def validate_query(self) -> Self:
        # Don't accept non-calendar ISO variants even if datetime accepts them.
        if any(date.fromisoformat(v).isoformat() != v for v in [self.start, self.end_inclusive]):
            raise ValueError("Use YYYY-MM-DD")
        for values in (
            self.group_by,
            self.boroughs,
            self.districts,
            self.categories,
            self.exclude,
            self.agencies,
        ):
            if len(values) != len(set(values)):
                raise ValueError("Duplicate dimension or selection")
        if not set(self.categories + self.exclude) <= set(CATEGORIES):
            raise ValueError("Use exact catalog categories")
        if not set(self.agencies) <= set(AGENCIES):
            raise ValueError("Use exact agency codes")
        if set(self.exclude) & set(self.categories):
            raise ValueError("Contradictory filters")
        if any(d not in DISTRICTS for d in self.districts) or (
            self.districts
            and self.boroughs
            and {DISTRICTS[d][0] for d in self.districts} != set(self.boroughs)
        ):
            raise ValueError("Inconsistent reported districts")
        if len(TIME.intersection(self.group_by)) > 1:
            raise ValueError("Choose one time grain")
        if self.revise:
            if self.focus:
                raise ValueError("Choose revise or focus")
            # A patch is revalidated in full against its source before dispatch.
            return self
        if self.baseline:
            if not self.group_by or TIME.intersection(self.group_by) or self.closure:
                raise ValueError("Baseline needs non-time groups and counts only")
            if (self.start, self.end_inclusive) == (
                self.baseline.start,
                self.baseline.end_inclusive,
            ):
                raise ValueError("Baseline must differ from the target period")
        elif self.order or self.leaders:
            raise ValueError("Order and leaders require baseline")
        if self.top and (not self.group_by or self.group_by[-1] in TIME):
            raise ValueError("Top needs a final non-time dimension")
        # With no inclusion filter the full denominator is already computed.
        if not self.categories:
            self.all_categories_base = False
        if self.all_categories_base and self.group_by[-1:] != ["category"]:
            raise ValueError("All-category base requires category last and a selection")
        return self

    def key(self) -> str:
        return self.model_copy(
            update={
                k: sorted(getattr(self, k))
                for k in ("categories", "exclude", "districts", "boroughs", "agencies")
            }
        ).model_dump_json(exclude={"focus", "revise"})


class Contrast(Parameters):
    before: str = Field(pattern=r"^E[1-9]\d{0,7}\.[1-9]\d{0,2}$")
    after: str = Field(pattern=r"^E[1-9]\d{0,7}\.[1-9]\d{0,2}$")
    metric: Literal["count", "share", "hours", "closed_percent", "daily"] = "count"


class Row(Parameters):
    labels: list[str] = []
    count: int | None = None
    base: int | None = None
    share: float | None = None
    rank: int | None = None
    delta: float | None = None
    change: float | None = None
    closed: int | None = None
    closed_percent: float | None = None
    eligible: int | None = None
    hours: float | None = None
    missing_close: int | None = None
    negative: int | None = None
    other_status: int | None = None
    over_year: int | None = None
    before: float | None = None
    after: float | None = None
    ratio: float | None = None
    days: int | None = None
    daily: float | None = None
    daily_delta: float | None = None
    closed_percent_delta: float | None = None
    hours_delta: float | None = None
    p25: float | None = None
    p75: float | None = None
    before_base: int | None = None
    before_share: float | None = None
    before_rank: int | None = None
    rank_delta: int | None = None
    share_delta: float | None = None
    net: int | None = None
    contribution: float | None = None


class Table(Parameters):
    id: str
    dataset: str = SOURCE
    edition: str = EDITION
    query: Query | None = None
    contrast: Contrast | None = None
    coverage: Literal["complete", "partial", "unavailable"] = "complete"
    total: int | None = None
    before_total: int | None = None
    rows: list[Row] = Field(default_factory=list, max_length=MAX_ROWS)
    truncated: bool = False
    ties_cut: bool = False
    reused: bool = False

    @property
    def selected_share(self) -> float | None:
        if (
            self.query
            and self.query.all_categories_base
            and self.query.group_by == ["category"]
            and self.rows
            and self.rows[0].base
            and self.total is not None
        ):
            return round(100 * self.total / self.rows[0].base, 2)
        return None

    @property
    def net(self) -> int | None:
        if self.before_total is None or self.total is None:
            return None
        return self.total - self.before_total

    @property
    def change(self) -> float | None:
        """Overall relative change uses the two full totals, never the displayed top rows."""
        return (
            100 * self.net / self.before_total
            if self.before_total and self.net is not None
            else None
        )

    def daily_pool(self, weekend: bool) -> tuple[int, int] | None:
        """Pool counts over calendar exposure, including observed zero-count days."""
        q = self.query
        if (
            not q
            or q.group_by != ["weekday"]
            or q.baseline
            or self.truncated
            or self.coverage != "complete"
            or self.total is None
        ):
            return None
        start = date.fromisoformat(q.start)
        end = date.fromisoformat(q.end_inclusive) + timedelta(days=1)
        indexes = range(5, 7) if weekend else range(5)
        days = sum(occurrences(start, end, i) for i in indexes)
        if not days:
            return None
        return sum(r.count for r in self.rows if WEEKDAYS.index(r.labels[0]) in indexes), days

    @property
    def weekend_daily(self) -> float | None:
        if pool := self.daily_pool(True):
            return round(pool[0] / pool[1], 2)
        return None

    @property
    def weekday_daily(self) -> float | None:
        if pool := self.daily_pool(False):
            return round(pool[0] / pool[1], 2)
        return None

    def public(self, metric: str | None = None) -> dict:
        # Compact, positive projection. No raw local ids, timings or provider output.
        columns = [
            k
            for k in Row.model_fields
            if k != "labels" and any(getattr(r, k) is not None for r in self.rows)
        ]
        q = self.query
        semantics = {}
        for name in ("weekend_daily", "weekday_daily"):
            if (pool := self.daily_pool(name == "weekend_daily")) is not None:
                semantics[f"[{self.id}.{name}]"] = {
                    "requests/day": getattr(self, name),
                    "requests": pool[0],
                    "days": pool[1],
                }
        extremes = self.extremes()
        if q and q.baseline and len(q.group_by) > 1:
            # A prefix has a complete population even when components are top-N.
            prefixes = {}
            for i, row in enumerate(self.rows, 1):
                prefixes.setdefault(
                    tuple(row.labels[:-1]),
                    dict(
                        scope=row.labels[:-1],
                        before=row.before_base,
                        after=row.base,
                        net=row.net,
                        net_slot=f"[{self.id}.{i}.net]",
                    ),
                )
            semantics["group_totals"] = list(prefixes.values())
            semantics["scope_rule"] = (
                "For each prefix use its net_slot. Table net covers the "
                "entire filter. Component delta and contribution belong to "
                "that prefix."
            )
        if q and not q.baseline and q.group_by and q.group_by[-1] in TIME:
            units = {
                "daily": "requests/day",
                "closed_percent": "percentage points",
                "hours": "hours",
            }
            active = metric if metric in units or metric == "share" else "count"
            columns = [k for k in columns if not k.endswith("_delta") or k == active + "_delta"]
            if active in units:
                allowed = {
                    active,
                    active + "_delta",
                    "count",
                    {"daily": "days", "closed_percent": "closed", "hours": "eligible"}[active],
                }
                columns = [k for k in columns if k in allowed]
                extremes = {k: v for k, v in extremes.items() if k.endswith("_" + active)}
            if metric == "count":
                columns = [k for k in columns if k in {"count", "delta", "change", "days"}]
                extremes = {
                    k: v for k, v in extremes.items() if k.endswith(("_count", "_delta", "_change"))
                }
            if active == "share":
                columns = [k for k in columns if k in {"count", "base", "share"}]
                extremes = {}
            semantics["series"] = {
                "metric": active,
                "difference_field": (
                    active + "_delta"
                    if active in units
                    else "calculate from shares"
                    if active == "share"
                    else "delta"
                ),
                "difference_unit": "percentage points"
                if active == "share"
                else units.get(active, "requests"),
                "calculation": (
                    "current minus adjacent previous from "
                    "unrounded operands; negative is decline. count is a level, "
                    "never a difference."
                ),
            }
        public = self.model_dump(
            include={
                "id",
                "query",
                "contrast",
                "coverage",
                "total",
                "before_total",
                "truncated",
                "ties_cut",
                "reused",
            },
            exclude_none=True,
            exclude_defaults=True,
        )
        if q and "series" in semantics and metric in {"daily", "count", "share"}:
            public.get("query", {}).pop("closure", None)
        return {
            **semantics,
            **public,
            "coverage": self.coverage,
            **(
                {
                    "net": self.net,
                    "change": round(self.change, 5) if self.change is not None else None,
                    "comparison": f"before_total → total; [{self.id}.change] = overall % change "
                    "if non-null. Row delta = count change; change = %; share_delta = pp. "
                    "Rank orders counts, NOT change. Contribution uses row.net, not table.net.",
                }
                if self.net is not None
                else {}
            ),
            "denominator": {
                "daily": "requests divided by included calendar days for this row",
                "closed_percent": "100 * closed / count in this row, at the snapshot",
                "hours": "median over eligible closed requests only",
            }.get(metric, self.denominator())
            if "series" in semantics
            else self.denominator(),
            **(
                {
                    "selection": {
                        "selected_only": self.total,
                        "all_categories": self.rows[0].base,
                        "pct_of_all": self.selected_share,
                        "pct_slot": f"[{self.id}.selected_share]",
                        "base_ref": f"{self.id}.1.base",
                        "note": "total is only selected categories, NEVER the denominator.",
                    }
                }
                if self.selected_share is not None
                else {}
            ),
            "dates": [self.query.start, self.query.end_inclusive] if self.query else None,
            "extremes": extremes,
            **(
                {"extreme_scope": "Named boroughs only. Unspecified is in totals, not ranked here."}
                if self.query
                and self.query.group_by == ["borough"]
                and any(r.labels == ["Unspecified"] for r in self.rows)
                else {}
            ),
            "columns": ["row", *(self.query.group_by if self.query else []), *columns],
            "rows": [
                [f"{self.id}.{n}", *r.labels, *(getattr(r, k) for k in columns)]
                for n, r in enumerate(self.rows, 1)
            ],
        }

    def denominator(self) -> str | None:
        if self.contrast:
            unit = {
                "count": "requests",
                "share": "percentage points",
                "closed_percent": "percentage points",
                "hours": "hours",
                "daily": "requests/day",
            }[self.contrast.metric]
            return f"change (%) and ratio vs before; delta in {unit}"
        if not self.query or not self.query.group_by:
            return None
        prefix = "/".join(self.query.group_by[:-1]) or "the whole selection"
        population = (
            "all categories after exclusions"
            if self.query.all_categories_base
            else "all filtered requests (any status)"
        )
        return (
            f"share = count / base within {prefix}; base = {population}, BEFORE any top cut. "
            "Never renormalize displayed rows."
        )

    def extremes(self) -> dict:
        if (
            not self.query
            or len(self.query.group_by) != 1
            or not self.rows
            or self.coverage != "complete"
            or self.truncated
            or self.query.all_categories_base
        ):
            return {}
        out = {}
        for metric in (
            "count",
            "delta",
            "change",
            "daily",
            "hours",
            "closed_percent",
            "share_delta",
            "rank_delta",
        ):
            pairs = [
                (i, getattr(r, metric))
                for i, r in enumerate(self.rows, 1)
                if getattr(r, metric) is not None
                and not (self.query.group_by == ["borough"] and r.labels == ["Unspecified"])
            ]
            if len(pairs) < 2:
                continue
            if metric in {"rank_delta", "share_delta"} and not any(v for _, v in pairs):
                continue  # No shifts, not two lists of every visible row.
            for kind, fn in [("min", min), ("max", max)]:
                n = fn(v for _, v in pairs)
                out[f"{kind}_{metric}"] = [f"{self.id}.{i}" for i, v in pairs if v == n]
            if metric == "delta":
                magnitude = max(abs(v) for _, v in pairs)
                out["max_abs_delta"] = [f"{self.id}.{i}" for i, v in pairs if abs(v) == magnitude]
        return out


class InvalidAction(Exception):
    """Only constant, public repair hints may be returned to the model."""


class Unverified(Exception):
    pass


def verify(c: Connection) -> None:
    # The legacy Reader authenticates the project owner. Drop privilege before
    # metadata or aggregate work; automatic reset on transaction end, even on error.
    if RESEARCH:
        safe = (
            c.info.get("research") is RESEARCH
            and c.exec_driver_sql(
                "SELECT current_setting('access_mode')='read_only' AND "
                "NOT current_setting('enable_external_access')"
            ).scalar_one()
        )
    else:
        c.exec_driver_sql("SET LOCAL ROLE pg_read_all_data")
        safe = c.exec_driver_sql(
            "SELECT current_user='pg_read_all_data' "
            "AND current_setting('transaction_read_only')='on' "
            "AND NOT has_table_privilege(current_user,'public.service_requests',"
            "'INSERT,UPDATE,DELETE,TRUNCATE')"
        ).scalar_one()
    if not safe:
        raise Unverified
    d = coverage.assistant_dataset(c)
    if (
        d["coverage"].get("status") != "verified"
        or d["coverage"].get("version") != EDITION
        or d["accepted_count"] != COUNT
    ):
        raise Unverified
    codes = (
        c.exec_driver_sql("SELECT agency_code FROM public.agencies ORDER BY 1 LIMIT 100")
        .scalars()
        .all()
    )
    if dictionary(c) != CATEGORIES or sorted(codes) != sorted(AGENCIES):
        raise Unverified


# Values are bound even for reviewed categories. Character data in results is
# subsequently mapped back to a closed vocabulary, not passed through verbatim.
EXPRESSIONS = {
    "category": "category_id",
    "borough": "administrative_area",
    "district": "ARRAY[administrative_area,community_board]",
    "agency": "agency_code",
    "weekday": "extract(isodow from created_at)::int",
    **{unit: f"date_trunc('{unit}',created_at)" for unit in TIME},
}


QUARTILES = ",".join(
    f"percentile_cont({p / 100}) WITHIN GROUP "
    "(ORDER BY extract(epoch FROM (closed_at-created_at))/3600) "
    f"FILTER(WHERE status='Closed' AND closed_at>=created_at) AS p{p}"
    for p in (25, 75)
)


def aggregate(c: Connection, q: Query, eid: str) -> Table:
    if q.revise:
        raise InvalidAction("Resolve the revision before reading")
    table = Table(id=eid, query=q)
    rows = collect(c, q, table)
    if q.baseline:
        from backend.app.ai.decomposition import decompose

        before = q.model_copy(
            update={**q.baseline.model_dump(), "baseline": None, "order": None, "leaders": None}
        )
        old = Table(id=eid, query=before)
        if table.coverage != "complete":
            raise InvalidAction("Compare only completely covered periods")
        earlier = collect(c, before, old)
        if old.coverage != "complete":
            raise InvalidAction("Compare only completely covered periods")
        decompose(table, earlier, rows)
    elif table.coverage == "complete" or any(r.count for r in rows):
        if not q.closure:
            from backend.app.ai.decomposition import recoded

            rows = recoded(q, rows)
        summarize(table, rows)
    return table


def collect(c: Connection, q: Query, table: Table) -> list[Row]:
    window = q.cohort()
    months = (
        [date.fromisoformat(m) for m in RESEARCH["complete_months"]]
        if RESEARCH
        else [date(2025, month, 1) for month in range(1, 11)]
    )
    state = coverage.availability(c, months, window)
    table.coverage = state
    if state == "unavailable":
        return []
    conditions = ["created_at >= %(start)s AND created_at < %(end)s"]
    params = {"start": window.start, "end": window.end}
    if q.boroughs:
        conditions.append("administrative_area = ANY(%(boroughs)s)")
        params["boroughs"] = q.boroughs
    if q.districts:
        conditions.append(
            "(administrative_area,community_board) IN "
            "(SELECT unnest(%(parents)s::text[]),unnest(%(boards)s::text[]))"
        )
        params["parents"], params["boards"] = map(
            list, zip(*(DISTRICTS[d] for d in q.districts), strict=True)
        )
    if q.agencies:
        conditions.append("agency_code = ANY(%(agencies)s)")
        params["agencies"] = q.agencies
    for key, negative in [("categories", False), ("exclude", True)]:
        if getattr(q, key) and (negative or not q.all_categories_base):
            params[key] = getattr(q, key)
            op = "NOT IN" if negative else "IN"
            conditions.append(
                f"category_id {op} (SELECT category_id FROM public.categories "
                f"WHERE category_label = ANY(%({key})s))"
            )
    expressions = EXPRESSIONS
    if RESEARCH and q.closure and "category" in q.group_by:
        # Group source IDs before computing percentiles, shares, or ranks. A
        # partial selector remains an exact-label query. Source rows stay intact.
        from backend.app.ai.decomposition import canonical_labels

        labels = canonical_labels(q)
        if labels:
            params["aliases"] = list(labels)
            params["canonical"] = list(labels.values())
            expressions = {
                **EXPRESSIONS,
                "category": """coalesce((SELECT target.category_id
              FROM (SELECT unnest(%(aliases)s::text[]) AS raw,
                           unnest(%(canonical)s::text[]) AS canonical) AS alias
              JOIN public.categories src ON src.category_label=alias.raw
              JOIN public.categories target ON target.category_label=alias.canonical
              WHERE src.category_id=service_requests.category_id), category_id)""",
            }
    group = [f"{expressions[k]} AS d{i}" for i, k in enumerate(q.group_by)]
    keys = [str(i + 1) for i in range(len(group))]
    fields = [
        f"(SELECT category_label FROM public.categories WHERE category_id=g.d{i}) AS label"
        for i, k in enumerate(q.group_by)
        if k == "category"
    ]
    select = ",".join([*group, atlas.STATS + "," + QUARTILES if q.closure else "count(*) AS count"])
    by = " GROUP BY " + ",".join(keys) if keys else ""
    sql = (
        f"WITH g AS (SELECT {select} FROM public.service_requests "
        f"WHERE {' AND '.join(conditions)}{by}) "
        f"SELECT {','.join(['g.*', *fields])} FROM g LIMIT 4097"
    )
    data = c.exec_driver_sql(sql, params).mappings().all()
    if len(data) > 4096:
        raise InvalidAction("Too many groups. Narrow dates or filters, or group more coarsely.")
    rows = []
    for record in data:
        labels = []
        for i, k in enumerate(q.group_by):
            value = record[f"d{i}"]
            if k == "category":
                value = record["label"]
                if value not in CATEGORIES:
                    raise Unverified
            elif k == "agency" and value not in AGENCIES:
                raise Unverified
            elif k == "borough" and value not in BOROUGHS:
                value = "Unspecified"
            elif k == "district":
                value = str(BY_REPORT.get(tuple(value), "Unassigned"))
            elif k == "weekday":
                value = WEEKDAYS[value - 1]
            elif k in TIME:
                value = value.date().isoformat()
            labels.append(value)
        if "Unassigned" in labels:
            # Don't merge distinct non-regular boards or pretend to cover the city.
            continue
        if q.closure:
            stats = Stats(**{key: record[key] for key in Stats.model_fields})
            Result(stats=stats)  # enforce 1A partition and eligibility identities
            row = Row(labels=labels, **stats.model_dump())
            if row.closed_percent is not None:
                row.closed_percent = round(row.closed_percent, 2)
            if row.hours is not None:
                row.hours = round(row.hours, 2)
                row.p25, row.p75 = (round(float(record[k]), 2) for k in ("p25", "p75"))
                if not 0 <= row.p25 <= row.hours <= row.p75:
                    raise Unverified
        else:
            row = Row(labels=labels, count=record["count"])
        rows.append(row)
    return rows


def difference(row: Row, before: float, after: float) -> None:
    row.delta = round(after - before, 4)
    if before:
        row.change = round(100 * (after - before) / before, 2)
        row.ratio = round(after / before, 3)


def next_bucket(first: str, grain: str) -> date:
    start = date.fromisoformat(first)
    if grain in ("day", "week"):
        return start + timedelta(days=1 if grain == "day" else 7)
    return (start + timedelta(days=32 if grain == "month" else 93)).replace(day=1)


def occurrences(start: date, end: date, weekday: int) -> int:
    """Count the given weekday in a half-open calendar interval."""
    weeks, rest = divmod((end - start).days, 7)
    return weeks + int((weekday - start.weekday()) % 7 < rest)


def summarize(table: Table, rows: list[Row]) -> None:
    """Rank and share within each prefix *before* top N. Never bridge missing time buckets."""
    q = table.query
    last = q.group_by[-1] if q.group_by else None
    groups = defaultdict(list)
    for r in rows:
        groups[tuple(r.labels[:-1])].append(r)
    table.total = 0
    for key in sorted(groups):
        members = sorted(groups[key], key=lambda r: (-r.count, r.labels))
        base = sum(r.count for r in members)
        rank = 1
        for i, row in enumerate(members):
            if i and row.count != members[i - 1].count:
                rank = i + 1
            if last:
                row.base, row.rank = base, rank
                if base:
                    row.share = round(100 * row.count / base, 2)
        if last == "weekday" and not q.top:
            members.sort(key=lambda r: WEEKDAYS.index(r.labels[-1]))
        # Calendar exposure belongs to the cohort regardless of axis order.
        if table.coverage == "complete" and not q.baseline:
            axis = next((i for i, dim in enumerate(q.group_by) if dim in TIME), None)
            for r in members:
                start = date.fromisoformat(q.start)
                end = date.fromisoformat(q.end_inclusive) + timedelta(days=1)
                if axis is not None:
                    start = max(start, date.fromisoformat(r.labels[axis]))
                    end = min(end, next_bucket(r.labels[axis], q.group_by[axis]))
                if end > start and r.count is not None:
                    days = (end - start).days
                    if "weekday" in q.group_by:
                        weekday = WEEKDAYS.index(r.labels[q.group_by.index("weekday")])
                        days = occurrences(start, end, weekday)
                        if not days:
                            continue
                    r.days = days
                    r.daily = round(r.count / r.days, 2)
        if last in TIME:
            members.sort(key=lambda r: r.labels)
            if table.coverage == "complete":
                for a, b in pairwise(members):
                    if next_bucket(a.labels[-1], last).isoformat() == b.labels[-1]:
                        difference(b, a.count, b.count)
                        for metric in ("daily", "closed_percent", "hours"):
                            if getattr(a, metric) is not None and getattr(b, metric) is not None:
                                setattr(
                                    b,
                                    metric + "_delta",
                                    round(unrounded(b, metric) - unrounded(a, metric), 6),
                                )
        if q.all_categories_base:
            members = [r for r in members if r.labels[-1] in q.categories]
        table.total += sum(r.count for r in members)
        if q.top and len(members) > q.top:
            table.ties_cut |= members[q.top - 1].count == members[q.top].count
            table.truncated = True
            members = members[: q.top]
        table.rows.extend(members)
    if len(table.rows) > MAX_ROWS:
        raise InvalidAction(
            "Over 120 visible rows. Set top per group, narrow filters, or use a coarser grain."
        )


def lookup(tables: list[Table], ref: str) -> tuple[Table, Row]:
    eid, _, pos = ref.partition(".")
    for t in tables:
        if t.id == eid and pos.isdecimal() and 1 <= int(pos) <= len(t.rows):
            return t, t.rows[int(pos) - 1]
    raise InvalidAction("Use an existing row ID, e.g. E1.2")


def refine(q: Query, tables: list[Table]) -> Query:
    """Drill into a displayed row, inheriting its *actual* clipped cohort.

    The model can change the projection but cannot insert invented dimensions,
    silently broaden filters, or bind to a row that has not yet been verified.
    """
    if q.revise:
        source = next((t for t in tables if t.id == q.revise), None)
        if not source or not source.query:
            raise InvalidAction("Revise an existing aggregate table ID")
        base = source.query.model_dump(exclude={"focus", "revise"})
        patch = q.model_dump(exclude_unset=True, exclude={"revise"})
        return Query.model_validate({**base, **patch})
    if not q.focus:
        return q
    source, row = lookup(tables, q.focus)
    parent = source.query
    if not parent or source.coverage != "complete":
        raise InvalidAction("Focus must be a complete aggregate row")
    base = parent.model_dump(
        include={
            "start",
            "end_inclusive",
            "categories",
            "boroughs",
            "agencies",
            "exclude",
            "districts",
        }
    )
    for dimension, value in zip(parent.group_by, row.labels, strict=True):
        if dimension in TIME:
            base["start"] = max(value, parent.start)
            last = (next_bucket(value, dimension) - timedelta(days=1)).isoformat()
            base["end_inclusive"] = min(last, parent.end_inclusive)
        elif dimension == "weekday":
            raise InvalidAction("Weekday is a pooled group, not a contiguous date interval")
        elif dimension == "district":
            code = int(value)
            base.update(districts=[code], boroughs=[DISTRICTS[code][0]])
        elif dimension == "borough":
            if value not in BOROUGHS:
                raise InvalidAction("Unassigned areas cannot be targeted")
            base["boroughs"] = [value]
            base["districts"] = [n for n in base["districts"] if DISTRICTS[n][0] == value]
        else:
            base["categories" if dimension == "category" else "agencies"] = [value]
    if any(getattr(q, k) != v for k, v in base.items() if k in q.model_fields_set):
        raise InvalidAction("Focus inherits its own filters. Supply only new grouping and metrics.")
    return Query.model_validate({**q.model_dump(), **base})


def unrounded(row: Row, metric: str) -> float:
    """Use verified component counts, not the two-decimal presentation, in differences."""
    if metric == "share" and row.base and row.count is not None:
        return 100 * row.count / row.base
    if metric == "closed_percent" and row.count and row.closed is not None:
        return 100 * row.closed / row.count
    if metric == "daily" and row.days and row.count is not None:
        return row.count / row.days
    return getattr(row, metric)


def contrast(action: Contrast, tables: list[Table], eid: str) -> Table:
    a, x = lookup(tables, action.before)
    b, y = lookup(tables, action.after)
    values = [getattr(r, action.metric) for r in [x, y]]
    if (
        None in values
        or a.coverage != "complete"
        or b.coverage != "complete"
        or a.edition != b.edition
        or action.before == action.after
    ):
        raise InvalidAction("Compare two distinct complete rows with a non-null common metric")
    row = Row(before=values[0], after=values[1])
    difference(row, unrounded(x, action.metric), unrounded(y, action.metric))
    return Table(id=eid, edition=a.edition, contrast=action, rows=[row])
