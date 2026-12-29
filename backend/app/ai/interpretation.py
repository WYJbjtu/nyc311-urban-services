"""Controlled natural language: a model may select or compose only supported clauses."""

import re

from backend.app.ai.contracts import USABLE, Evidence, Execution, Question

# Alternatives are offered without disclosing the correct direction. Validate the model's
# wording against the same evidence the renderer uses. No arbitrary prose reaches React.
CLAUSES = {
    "volume": (
        "These are reports, not distinct incidents.",
        "这里统计的是请求次数，不是独立事件数。",
    ),
    "quality": (
        "Volume alone cannot establish service quality or safety.",
        "请求量不能单独说明服务质量或安全程度。",
    ),
    "partial": (
        "Only part of the period is observed; the total is unknown.",
        "仅覆盖部分时段，无法确定全期总量。",
    ),
    "coverage": ("The requested period is fully covered.", "所选时段的数据覆盖完整。"),
    "closure": (
        "The median excludes missing or negative closure intervals.",
        "中位数不包括缺失或为负的结案时长。",
    ),
    "sla": ("Recorded closure time is not a service guarantee.", "记录的结案时长不代表服务承诺。"),
    "rank": (
        "The ranking reflects report counts, not severity.",
        "排名依据请求量，不代表问题严重程度。",
    ),
    "cut": ("Only the highest-volume groups are shown.", "这里只列出请求量排名靠前的组别。"),
    "buckets": (
        "Only observed calendar buckets within the selection are counted.",
        "只统计所选时段内有记录的日历分组。",
    ),
    "first": ("The first area had more reports.", "第一个地区的请求量更多。"),
    "second": ("The second area had more reports.", "第二个地区的请求量更多。"),
    "equal": ("The two areas had equal report counts.", "两个地区的请求量相同。"),
    "up": (
        "The last observed bucket exceeded the first.",
        "最后一个有记录的时段请求量高于第一个。",
    ),
    "down": (
        "The last observed bucket was below the first.",
        "最后一个有记录的时段请求量低于第一个。",
    ),
    "flat": ("The first and last observed counts were equal.", "首尾两个有记录时段的请求量相同。"),
}


def chinese(question: Question) -> bool:
    return bool(re.search(r"[\u3400-\u9fff]", question.message))


def clauses(question: Question, results: list[Evidence], *, validate: bool) -> list[str]:
    scoped = [e for e in results if e.scope and e.status in USABLE]
    if not scoped:
        return []
    analytical = [e for e in scoped if e.tool_name != "get_data_coverage"]
    keys: list[str]
    if any(e.status == "partial" for e in scoped):
        keys = ["partial"]
    elif not analytical:
        keys = ["coverage"]
    elif len(analytical) == 2 and all(e.data and e.data.stats for e in analytical):
        a, b = (e.data.stats.count for e in analytical)
        keys = (
            ["first" if a > b else "second" if a < b else "equal"]
            if validate
            else ["first", "second", "equal"]
        )
        keys += ["quality"]
    elif analytical[0].tool_name == "get_closure_statistics":
        keys = ["closure", "sla"]
    elif analytical[0].tool_name == "get_grouped_statistics":
        keys = ["rank"]
        if analytical[0].data.truncated:
            keys.append("cut")
    elif analytical[0].tool_name == "get_request_trend":
        rows = analytical[0].data.items
        keys = []
        if len(rows) > 1:
            delta = rows[-1].count - rows[0].count
            keys = (
                ["up" if delta > 0 else "down" if delta < 0 else "flat"]
                if validate
                else ["up", "down", "flat"]
            )
        keys.append("buckets")
    else:
        keys = ["volume", "quality"]
    return [CLAUSES[key][int(chinese(question))] for key in keys]


def interpret(
    question: Question, results: list[Evidence], text: str | None, trace: Execution
) -> str | None:
    valid = clauses(question, results, validate=True)
    if not valid:
        return None
    # At most two literal clauses in the user's language, with at least the primary
    # relation for comparisons/trends. Replace contradictory, novel or numerical claims.
    allowed = set(valid) | {f"{a} {b}" for a in valid for b in valid if a != b}
    directional = any(
        valid[0] in CLAUSES[k] for k in ("first", "second", "equal", "up", "down", "flat")
    )
    if text in allowed and (not directional or valid[0] in text):
        trace.explanation_source = "validated_model"
        return text
    trace.explanation_source = "renderer"
    return valid[0]
