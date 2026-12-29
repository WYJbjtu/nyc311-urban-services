"""Check explicit cross-source measurements independently of the planner's broad goal tags.

No tool dispatch here: a single joined read can witness several measures. Only public
observations are inspected, never market data, screening outcomes or generated answers.
"""

import re
from dataclasses import dataclass, field

from backend.app.ai import temporal
from backend.app.ai.contracts import Dates
from backend.app.ai.decision_checks import matched_months
from backend.app.ai.decisions import Reply
from backend.app.ai.meaning import Objective, aligns, no_lookup, window
from backend.app.ai.presentation import sentences
from backend.app.ai.workspace import Workspace

LABEL = {"volume": "311", "housing": "HPD", "weather": "NOAA", "comparison": "MTA YoY"}
HINT = {
    "volume": "311 requests: queries or housing.compare_311 (exact categories), NOT violations",
    "housing": "HPD notices: housing with requested conditions/classes, not a 311 agency filter",
    "weather": "weather observations: studies, not availability metadata",
    "comparison": "official matched totals & change_pct: history kind yoy, target window only",
}


def named_goals(text: str, o: Objective) -> set[str]:
    # A source mentioned in a discussion or excluded from the request isn't an order
    # to run a tool. Keep ordinary single-source and residential screens model-led.
    if not (o.comparison or o.period) or o.mode == "discuss" or no_lookup(text):
        return set()
    if o.complete_month:
        return {"volume"}
    positive = re.sub(
        r"(?:without|not|ignore|exclude|不用|不要|不含|排除|忽略)\s*(?:311|HPD|weather|天气|气温)",
        "",
        text,
        flags=re.I,
    )
    sources = temporal.event_sources(positive)
    if "hpd" in sources and not re.search(
        r"violations?|违规|违章|HPD\s*(?:和|与|及|$)", positive, re.I
    ):
        sources.discard("hpd")  # HPD may instead be the selected 311 agency.
    if len(sources) < 2:
        return set()
    return {
        g
        for g, key in (("volume", "311"), ("housing", "hpd"), ("weather", "weather"))
        if key in sources
    }


@dataclass
class Proof:
    ids: dict[str, list[str]] = field(default_factory=dict)
    gaps: dict[str, str] = field(default_factory=dict)

    def hints(self) -> list[str]:
        return [f"{HINT[k]} · {v}" for k, v in self.gaps.items()]

    def audit(self, reply: Reply) -> None:
        if reply.pending or reply.status not in {"partial", "success", "unavailable"}:
            return
        x = reply.execution
        x.objectives = sorted(set(x.objectives) | self.ids.keys() | self.gaps.keys())
        for goal, ids in self.ids.items():
            if goal not in x.unanswered:
                x.completed = sorted({*x.completed, goal})
                x.delivered_by[goal] = ids
        if self.gaps:
            x.unanswered = sorted(set(x.unanswered) | self.gaps.keys())
            x.completed = sorted(set(x.completed) - self.gaps.keys())
            for goal in self.gaps:
                x.delivered_by.pop(goal, None)
            if reply.status == "success":
                reply.status = "partial"

    def disclose(self, reply: Reply, zh: bool) -> None:
        if reply.pending or reply.status not in {"partial", "success", "unavailable"}:
            return
        if self.ids:
            self.show_scalars(reply, zh)
        if not self.gaps:
            return
        # Do not let an unsupported directional claim survive a failed repair.
        parts = []
        for sentence in sentences(reply.answer):
            referenced = temporal.event_sources(sentence)
            if any(
                ("weather" if g == "weather" else LABEL[g].lower()) in referenced for g in self.gaps
            ) and re.search(
                r"more|fewer|higher|lower|rose|fell|increased|decreased|更多|更少|更高|更低|上升|下降",
                sentence,
                re.I,
            ):
                reply.execution.removed_claims += 1
            else:
                parts.append(sentence)
        note = "未核实完整结果：" if zh else "Full result not verified: "
        note += "; ".join(f"{LABEL[k]} · {span}" for k, span in self.gaps.items())
        reply.answer = ("".join(parts).strip() + "\n\n" + note).strip()

    def show_scalars(self, reply: Reply, zh: bool) -> None:
        """A cited source without a visible measurement is not a numerical answer."""
        lines = []
        for item in [*reply.evidence, *reply.housing, *reply.studies]:
            if len(item.rows) != 1 or not item.query:
                continue  # grouped results have their own tables; never total a top-N page
            q = item.query
            cells = []
            for goal, ids in self.ids.items():
                if item.id not in ids:
                    continue
                label, unit = LABEL[goal], ""
                if item.id.startswith("E"):
                    if q.group_by or q.baseline or f"{item.id}.1.count" in reply.references:
                        continue
                    ref, value, refs = f"{item.id}.total", item.total, reply.references
                else:
                    key = "violations" if goal == "housing" else "requests"
                    if goal == "weather":
                        if q.operation != "summary":
                            continue
                        temp = q.variable.startswith("T")
                        label = q.variable + (" 日均" if zh else " daily mean")
                        key, unit = "daily_mean", " °C" if temp else " mm"
                        if q.variable in {"PRCP", "SNOW"}:
                            key, label = "daily_sum_mm", q.variable + (" 合计" if zh else " total")
                    ref = f"{item.id}.1.{key}"
                    value, refs = item.rows[0].metrics.get(key), reply.study_references
                if value is not None and ref not in refs:
                    cells.append(f"{label}: {value:,.2f}".rstrip("0").rstrip(".") + unit)
                    refs.append(ref)
                    reply.execution.checked_metrics += 1
            if cells:
                lines.append(f"{q.start} – {q.end_inclusive} · " + " · ".join(cells))
        if lines:
            reply.answer = (reply.answer + "\n\n" + "\n".join(lines)).strip()
            reply.execution.grounded = True


def check(required: set[str], o: Objective, data: Workspace | Reply) -> Proof:
    """Use the workspace before planning and only what reached the reply at delivery."""
    proof = Proof()
    target = matched_months(o.comparison)
    reports = [t for t in data.transit if t.query.kind == "yoy"]
    if target and reports:
        n = int(target.end_inclusive[5:7]) - int(target.start[5:7]) + 1
        ids = [
            t.id
            for t in reports
            if t.rows
            and t.query.start == target.start
            and t.query.end == target.end_inclusive
            and t.rows[0].metrics.get("months") == n
            and all(t.rows[0].metrics.get(k) is not None for k in ("rides", "prior", "change_pct"))
        ]
        if ids:
            proof.ids["comparison"] = ids
        else:
            proof.gaps["comparison"] = f"{target.start} – {target.end_inclusive}"
    if not required or any(t.query.operation == "compare" for t in data.transit):
        return proof
    periods = (
        [o.comparison.before, o.comparison.after]
        if o.comparison
        else [o.complete_month or o.period]
    )
    tables = data.evidence if isinstance(data, Reply) else data.tables
    observations: dict[str, list[tuple[str, Dates]]] = {g: [] for g in LABEL}

    def requested(labels: list[str]) -> bool:
        # Never let an unrelated cohort (even one with the same total) close a request.
        expected = o.categories or ([o.numerator] if o.numerator else [])
        return not expected or {v.casefold() for v in labels} == {v.casefold() for v in expected}

    for t in o.observations(tables):
        q = t.query
        if not q or t.total is None or t.coverage != "complete" or not requested(q.categories):
            continue
        observations["volume"].append((t.id, window(q)))
        if q.baseline and t.before_total is not None:
            observations["volume"].append((t.id, q.baseline))
        elif o.comparison and len(q.group_by) == 1 and aligns(o.comparison, q):
            labels = {r.labels[0] for r in t.rows if r.labels and r.count is not None}
            observations["volume"].extend((t.id, p) for p in periods if p.start in labels)
    for h in data.housing:
        if any(row.metrics.get("violations") is not None for row in h.rows):
            observations["housing"].append((h.id, window(h.query)))
        if (
            h.query.compare_311
            and requested(h.query.compare_311)
            and any(row.metrics.get("requests") is not None for row in h.rows)
        ):
            observations["volume"].append((h.id, window(h.query)))
    for s in data.studies:
        # Summary statistics may have valid days but no whole weekly bucket.
        if s.query.operation != "coverage" and any(
            r.metrics.get("daily_mean") is not None
            if s.query.operation == "summary"
            else r.metrics.get("n")
            for r in s.rows
        ):
            observations["weather"].append((s.id, window(s.query)))
            if (
                s.query.linked
                and requested(s.query.categories)
                and any(r.lag is not None and r.metrics.get("n") for r in s.rows)
            ):
                observations["volume"].append((s.id, window(s.query)))
    for p in data.profiles:
        if (
            p.query.denominator
            and requested(p.query.categories)
            and any(r.metrics.get("count") is not None for r in p.rows)
        ):
            observations["volume"].append((p.id, window(p.query)))
            if p.query.exposure:
                observations["weather"].append((p.id, window(p.query)))
    for goal in sorted(required):
        rows = observations[goal]
        missing = [
            f"{p.start} – {p.end_inclusive}"
            for p in periods
            if p and not any(span == p for _, span in rows)
        ]
        if missing:
            proof.gaps[goal] = ", ".join(missing)
        elif rows:
            proof.ids[goal] = list(dict.fromkeys(eid for eid, span in rows if span in periods))
    return proof
