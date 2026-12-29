"""Calendar, not row, alignment. No imputation or pooled station-day samples."""

import calendar
import math
from collections import defaultdict
from datetime import date, timedelta
from statistics import correlation, fmean, linear_regression

from backend.app.ai.datasets import Facts, Point, Series, Study, StudyResult
from backend.app.ai.semantic import Unverified


def period(days: list[Point], q: Study) -> dict[str, int | float | None]:
    """All available calendar days. A chart/fit filter is not an observation gap."""
    xs = [p.value for p in days if p.value is not None]
    metrics = {
        "calendar_days": len(days),
        "daily_n": len(xs),
        "missing_days": len(days) - len(xs),
        "daily_mean": round(fmean(xs), 4) if xs else None,
    }
    if q.variable in {"PRCP", "SNOW"}:
        metrics["daily_sum_mm"] = round(math.fsum(xs), 4) if xs else None
    if q.operation == "summary" and q.grain == "day" and q.variable in {"TAVG", "PRCP"}:
        # Publish only complete calendar-month summaries; never send daily points
        # to the planner or mistake a partial precipitation sum for a monthly total.
        months: dict[tuple[int, int], list[float]] = defaultdict(list)
        for p in days:
            if p.value is not None:
                d = date.fromisoformat(p.date)
                months[d.year, d.month].append(p.value)
        for (year, month), values in months.items():
            if len(values) == calendar.monthrange(year, month)[1]:
                prefix = f"month_{year}_{month:02d}"
                if q.variable == "TAVG":
                    metrics[prefix + "_mean_c"] = fmean(values)
                else:
                    metrics[prefix + "_total_mm"] = math.fsum(values)
    if q.grain == "week":
        groups = defaultdict(int)
        for p in days:
            groups[date.fromisoformat(p.date).isocalendar()[:2]] += 1
        metrics["partial_weeks"] = sum(n < 7 for n in groups.values())
        metrics["edge_days"] = sum(n for n in groups.values() if n < 7)
    return metrics


def weekly(days: list[Point], variable: str) -> list[Point]:
    """Label by Monday. Partial weeks, including window edges, have no weekly estimate."""
    groups = defaultdict(list)
    for point in days:
        d = date.fromisoformat(point.date)
        groups[(d - timedelta(days=d.weekday())).isoformat()].append(point)
    reduce = sum if variable in {"PRCP", "SNOW"} else fmean
    points = []
    for monday, group in groups.items():
        values = [p.value for p in group if p.value is not None]
        counts = [p.count for p in group if p.count is not None]
        ids = sorted({sid for p in group for sid in p.ids}) if len(values) == 7 else []
        points.append(
            Point(
                date=monday,
                value=reduce(values) if len(values) == 7 else None,
                count=sum(counts) if len(counts) == 7 else None,
                ids=ids,
                contributors=len(ids),
                derived=sum(p.derived for p in group) if ids else 0,
            )
        )
    return points


def index(series: Series) -> dict[date, Point]:
    by_date = {date.fromisoformat(p.date): p for p in series.points}
    if len(by_date) != len(series.points):
        raise Unverified
    return by_date


def paired(
    series: Series, lag: int, grain: str, common: set[date] | None
) -> list[tuple[date, float, int]]:
    points = index(series)
    shift = timedelta(days=lag * (7 if grain == "week" else 1))
    return [
        (d, p.value, other.count)
        for d, p in sorted(points.items())
        if (common is None or d in common)
        and p.value is not None
        and (other := points.get(d + shift)) is not None
        and other.count is not None
    ]


def corr(x: list[float], y: list[float], *, rank: bool = False) -> float | None:
    if len(x) < 3 or len(set(x)) < 2 or len(set(y)) < 2:
        return None
    # Python 3.12 computes average ranks for ties (important for dry days).
    r = correlation(x, y, method="ranked" if rank else "linear")
    return round(r, 5)


def association(
    series: Series, i: int, lag: int, q: Study, common: set[date] | None
) -> list[Facts]:
    data = paired(series, lag, q.grain, common)
    x = [w for _, w, _ in data]
    y = [count for _, _, count in data]
    metrics = {"n": len(data), "pearson": corr(x, y), "spearman": corr(x, y, rank=True)}
    if metrics["pearson"] is not None:
        fit = linear_regression(x, y)
        metrics.update(slope=round(fit.slope, 5), intercept=round(fit.intercept, 5))
    if q.grain == "day":
        # A descriptive robustness check, not a time-series model or a causal adjustment.
        groups = defaultdict(list)
        for day, value, count in data:
            # Remove the local calendar-month effect, not an average of two Januaries.
            groups[day.year, day.month, day.weekday()].append((value, count))
        residuals = []
        for group in groups.values():
            if len(group) < 2:
                continue
            mx, my = map(fmean, zip(*group, strict=True))
            residuals.extend((v - mx, c - my) for v, c in group)
        metrics.update(
            within_n=len(residuals),
            within_month_weekday_r=corr([v for v, _ in residuals], [c for _, c in residuals]),
        )
        changes = [
            (b[1] - a[1], b[2] - a[2])
            for a, b in zip(data, data[1:], strict=False)
            if (b[0] - a[0]).days == 1
        ]
        metrics.update(
            change_n=len(changes), change_r=corr([a for a, _ in changes], [b for _, b in changes])
        )
    rows = [Facts(label=series.label, series=i, lag=lag, metrics=metrics)]
    if q.bins:
        bounds = [-math.inf, *q.bins, math.inf]
        for lo, hi in zip(bounds, bounds[1:], strict=False):
            observations = [n for _, v, n in data if lo <= v < hi]
            rows.append(
                Facts(
                    label=f"{series.label} [{lo:g}, {hi:g})",
                    series=i,
                    lag=lag,
                    metrics={
                        "n": len(observations),
                        "mean_requests": round(fmean(observations), 3) if observations else None,
                    },
                )
            )
    return rows


def describe(result: StudyResult, positions: list[int]) -> None:
    """Each call concerns ONE complaint population. Never stack it across stations."""
    if not positions:
        return
    q = result.query
    selected = [result.series[i] for i in positions]
    available = [{d for d, p in index(s).items() if p.value is not None} for s in selected]
    intersection = set.intersection(*available)
    common = intersection if q.common_dates and len(positions) > 1 else None
    if len(positions) > 1:
        result.notes.append(
            "Common weather dates only in comparisons and fits within each area."
            if q.common_dates
            else "Station samples differ; compare n and gaps, not pooled rows."
        )
        maps = [index(s) for s in selected]
        spreads = [max(a) - min(a) for d in intersection if (a := [m[d].value for m in maps])]
        result.rows.append(
            Facts(
                label=selected[0].label.split(" · ")[0] + " · simultaneous range",
                metrics={
                    "stations": len(selected),
                    "common_n": len(intersection),
                    "mean_range": round(fmean(spreads), 4) if spreads else None,
                    "max_range": round(max(spreads), 4) if spreads else None,
                },
            )
        )
    for i in positions:
        s = result.series[i]
        valid = [p for p in s.points if p.value is not None]
        if common is not None:
            s.fit_excluded_dates = [
                p.date for p in valid if date.fromisoformat(p.date) not in common
            ]
        xs = [p.value for p in valid if common is None or date.fromisoformat(p.date) in common]
        stats = {
            "stations": len(s.members),
            "available": len(valid),
            **s.period,
            "gaps": len(s.points) - len(valid) - (s.period.get("partial_weeks") or 0),
            "derived_periods": sum(p.derived > 0 for p in valid),
            "n": len(xs),
            "mean": round(fmean(xs), 4) if xs else None,
            "min": round(min(xs), 4) if xs else None,
            "max": round(max(xs), 4) if xs else None,
        }
        if len(s.members) == 1:
            stats["km"] = s.members[0].distance_km
        if xs and q.variable in {"PRCP", "SNOW"}:
            stats["sum_mm"] = round(sum(xs), 4)
        result.rows.append(Facts(label=s.label, series=i, metrics=stats))
        if q.linked:
            for lag in q.lags:
                result.rows.extend(association(s, i, lag, q, common))
