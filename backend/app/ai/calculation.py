"""Small, pure calculator. No expression interpreter, I/O or model-defined functions."""

from decimal import Decimal, DecimalException, localcontext
from math import prod
from statistics import median
from typing import Annotated, Literal

from pydantic import Field, StrictFloat

from backend.app.ai.meaning import Comparison
from backend.app.ai.metrics import check_series, resolve
from backend.app.ai.semantic import InvalidAction, Table
from backend.app.schemas.query import Parameters

Cell = Annotated[str, Field(pattern=r"^E[1-9]\d{0,7}(?:\.[1-9]\d{0,2})?\.[a-z_0-9]{1,20}$")]
Prior = Annotated[str, Field(pattern=r"^C[1-9]\d{0,7}$")]
Scalar = Annotated[StrictFloat, Field(allow_inf_nan=False, ge=-1e15, le=1e15)]


class Calculation(Parameters):
    op: Literal[
        "sum",
        "subtract",
        "multiply",
        "divide",
        "percent",
        "change",
        "mean",
        "median",
        "min",
        "max",
        "rank",
    ]
    args: list[Scalar | Cell | Prior] = Field(min_length=1, max_length=120)


class Result(Calculation):
    id: str
    values: list[float]
    value: float

    @property
    def refs(self) -> list[str]:
        return [a for a in self.args if isinstance(a, str)]

    @property
    def metric(self) -> str:
        if len(self.refs) == 2:
            if self.op == "subtract" and all(
                r.endswith((".share", ".before_share")) for r in self.refs
            ):
                return "share_delta"
            if self.op == "percent":
                if self.refs[1].endswith((".base", ".before_base")):
                    return "share"
                if self.refs[1].endswith(".net"):
                    return "contribution"
        return self.op

    @property
    def display(self) -> str:
        return f"{self.value:,.8f}".rstrip("0").rstrip(".") + (
            "%" if self.op in {"percent", "change"} else ""
        )


def calculate(
    action: Calculation,
    tables: list[Table],
    key: str,
    comparison: Comparison | None = None,
    *,
    previous: list[Result] | None = None,
) -> Result:
    # Only scalar hypotheses can compose. Evidence cells must always go through
    # resolve and unit/scope checks, never through a scalar proxy. Keep the wire
    # receipt numeric and the original dependency IDs in the tool timeline.
    if any(isinstance(v, str) and v.startswith("C") for v in action.args):
        usable = {c.id: c.value for c in previous or [] if not c.refs}
        if any(isinstance(v, str) and v not in usable for v in action.args):
            raise InvalidAction("Use only earlier hypothetical calculations with scalar inputs.")
        inputs = [usable[v] if isinstance(v, str) else v for v in action.args]
        if any(abs(v) > 1e15 for v in inputs):
            raise InvalidAction("Rescale the intermediate inputs.")
        action = action.model_copy(update={"args": inputs})
    metrics = [resolve(tables, a) for a in action.args if isinstance(a, str)]
    if len({m.edition for m in metrics}) > 1:
        raise InvalidAction("Use one edition.")
    if action.op not in {"multiply", "divide"} and len({m.unit for m in metrics}) > 1:
        raise InvalidAction("Use like units for this calculation.")
    if len(metrics) == 2:
        a, b = metrics
        if action.op in {"change", "subtract"} and a.scope.dates != b.scope.dates:
            check_series(a, b)
            before, after = (a, b) if action.op == "change" else (b, a)
            if comparison and (before.scope.dates, after.scope.dates) != (
                comparison.before,
                comparison.after,
            ):
                raise InvalidAction("Use the requested comparison order and periods.")
        if action.op in {"percent", "divide"} and b.name in {"base", "before_base", "net"}:
            if b.name == "net":
                if a.name != "delta" or not (
                    a.row == b.row or (a.row.partition(".")[0] == b.row and len(a.scope.axes) == 1)
                ):
                    raise InvalidAction("Use component delta and its matching net change.")
            elif a.row != b.row or (a.name, b.name) not in {
                ("count", "base"),
                ("before", "before_base"),
            }:
                raise InvalidAction("Use the matching count, row and period for the denominator.")
    cells = {m.ref: m.value for m in metrics}
    values = [cells[a] if isinstance(a, str) else a for a in action.args]
    try:
        with localcontext() as ctx:
            ctx.prec = 32
            xs = [Decimal(str(v)) for v in values]
            if action.op in {"subtract", "divide", "percent", "change"} and len(xs) != 2:
                raise InvalidAction("This operation requires two operands.")
            x = xs[0]
            match action.op:
                case "subtract":
                    value = x - xs[1]
                case "multiply":
                    if len(xs) < 2 or (metrics and len(xs) != 2):
                        raise InvalidAction(
                            "Multiply two values, or two or more scalar assumptions."
                        )
                    value = prod(xs)
                case "divide":
                    value = x / xs[1]
                case "percent":
                    value = 100 * x / xs[1]
                case "change":
                    value = 100 * (xs[1] - x) / x
                case "mean":
                    value = sum(xs) / len(xs)
                case "median":
                    value = median(xs)
                case "min":
                    value = min(xs)
                case "max":
                    value = max(xs)
                case "rank":
                    value = 1 + sum(v > x for v in xs)
                case "sum":
                    value = sum(xs)
            if abs(value) > 1e30 or 0 < abs(value) < Decimal("0.00000001"):
                raise InvalidAction("Rescale the inputs to avoid display overflow or underflow.")
            return Result(**action.model_dump(), id=key, values=values, value=float(value))
    except DecimalException:
        raise InvalidAction("Undefined arithmetic. Check the denominator.") from None
