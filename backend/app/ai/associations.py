"""Descriptive relationships for aligned public aggregate rows, never individual records."""

from statistics import linear_regression

from backend.app.ai.acs_metrics import Cells
from backend.app.ai.weather_stats import corr


def association(
    rows: list[Cells], x: str, y: str, *, sensitivity: dict[str, str] | None = None
) -> Cells:
    """One key-aligned row per area. Preserve the same sample for each rate comparison."""
    variants = sensitivity or {}
    pairs = [row for row in rows if all(row.get(k) is not None for k in (x, y, *variants.values()))]
    summary: Cells = {"n": len(pairs)}
    xs = [row[x] for row in pairs]
    for prefix, key in [("", y), *variants.items()]:
        ys = [row[key] for row in pairs]
        summary[prefix + "pearson"] = corr(xs, ys)
        summary[prefix + "spearman"] = corr(xs, ys, rank=True)

    if summary["pearson"] is not None:
        ys = [row[y] for row in pairs]
        slope, intercept = linear_regression(xs, ys)
        # Suppress floating point noise at a perfect fit before ranking.
        threshold = max(map(abs, ys)) * 1e-12
        for row in pairs:
            residual = row[y] - (intercept + slope * row[x])
            row["residual"] = residual if abs(residual) > threshold else 0.0
        for row in pairs:
            row["residual_rank"] = 1 + sum(a["residual"] > row["residual"] for a in pairs)
    return summary


FIT_NOTE = (
    "Descriptive only. residual = observed outcome minus fitted value on the unweighted "
    "least-squares line with intercept, in outcome units. residual_rank 1 = highest signed "
    "residual. No causal, significance or individual inference."
)
