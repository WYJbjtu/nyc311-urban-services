"""Only render facts from validated evidence. Never quote free-form provider output."""

from backend.app.ai.boundary import sign
from backend.app.ai.contracts import (
    USABLE,
    Action,
    Answer,
    Context,
    Evidence,
    Execution,
    Question,
    Status,
)
from backend.app.ai.interpretation import chinese, interpret

ZH = {
    "unverified": "无法核实本地数据版本，因此不提供统计结果。",
    "unavailable": "所选时段没有经核实的数据覆盖，并不代表请求量为零。",
    "invalid_parameters": "请核对日期、问题类别、社区区号或排名数量。",
    "ambiguous_area": "请指定所属行政区及社区区号。可选地区见下方。",
    "ambiguous_problem": "请选择下方的确切问题类别。这些类别不能合并计算。",
    "unsupported": "仅支持纽约市、行政区及申报社区区级别的历史公共服务请求汇总。",
    "suppressed": "该结果不予显示，不能据此推断请求量。",
    "database_timeout": "数据库查询超时，请缩短时段后重试。",
    "database_unavailable": "无法访问已核实的数据库，未推测结果。",
    "provider_failure": "模型未返回有效结果，未推测答案。",
    "budget_exhausted": "已达到分析或调用预算上限。",
    "cancelled": "请求已取消。",
    "clarify": "请明确地区、时段及要统计的指标或具体类别。",
    "DATES": "请提供年月或明确的起止日期。",
    "AREA": "请指定纽约市行政区或社区区号。",
    "PROBLEM": "请指定确切的问题类别。",
}

MESSAGES = {
    "unverified": "The installed edition could not be verified. No statistics are available.",
    "unavailable": "No verified coverage for these dates. This does not mean zero requests.",
    "invalid_parameters": "Check the dates, problem label and reported district, then ask again.",
    "ambiguous_area": "Which reported district do you mean? Include its borough.",
    "ambiguous_problem": "Which exact problem label do you mean? These categories are separate.",
    "unsupported": "I can only look up historical NYC 311 aggregates by city, borough or reported "
    "community district. Try a request count, ranking, trend or closure summary.",
    "suppressed": "That result is withheld. No count can be inferred.",
    "database_timeout": "The database timed out. Try a shorter interval.",
    "database_unavailable": "The checked database is unavailable. No answer was inferred.",
    "provider_failure": "The model did not return a usable response. No answer was inferred.",
    "budget_exhausted": "The analysis reached its execution limit. Try a simpler question.",
    "cancelled": "The request was cancelled.",
    "clarify": "Please specify a place, period and request metric.",
}
CLARIFICATIONS = {
    "DATES": "Which calendar month and year or exact start and end dates should I use?",
    "AREA": "Which NYC borough or reported community district should I use?",
    "PROBLEM": "Which exact NYC 311 problem label should I use?",
}


def describe(item: Evidence, zh: bool = False) -> tuple[str, str]:
    data = item.data
    scope = item.scope
    if not scope:
        if data.areas:
            return data.areas[0].name, "data.areas"
        return ("问题类别：" if zh else "Exact problem label: ") + data.labels[0], "data.labels"
    area = scope.borough.title() if scope.borough else ("纽约市" if zh else "New York City")
    if scope.district:
        area += (
            f" 第{scope.district % 100}区" if zh else f" reported district {scope.district % 100}"
        )
    if scope.category_label:
        area += " · " + scope.category_label
    prefix = f"{area}, {scope.start} to {scope.end_inclusive} ({item.coverage.status}): "
    if zh:
        coverage = "完整覆盖" if item.coverage.status == "complete" else "部分覆盖"
        prefix = f"{area}，{scope.start} 至 {scope.end_inclusive}（{coverage}）："
    if item.tool_name == "get_data_coverage":
        return prefix + (
            "已核实历史数据覆盖。" if zh else "historical coverage checked."
        ), "coverage.status"
    if item.status == "empty":
        return prefix + (
            "没有符合条件的请求。" if zh else "no matching requests in this verified period."
        ), "data"
    if not data:
        return prefix + (
            "未观测到请求，实际总量未知。" if zh else "no observations; total unknown."
        ), "coverage.status"
    if data.stats:
        s = data.stats
        if item.tool_name == "get_closure_statistics":
            if zh:
                median = f"{s.hours:,.2f} 小时" if s.hours is not None else "未知"
                return (
                    prefix
                    + f"结案时长中位数为{median}；{s.count:,} 条请求中"
                    + f"有 {s.eligible:,} 条符合条件。",
                    "data.stats",
                )
            median = f"{s.hours:,.2f} wall-clock hours" if s.hours is not None else "unavailable"
            return (
                prefix + f"median recorded closure {median}; {s.eligible:,} eligible of "
                f"{s.count:,} requests.",
                "data.stats",
            )
        total = f"观测到 {s.count:,} 条请求。" if zh else f"{s.count:,} observed requests."
        return prefix + total, "data.stats.count"
    if data.dimension:
        first = data.items[0]
        label = first.label if first.label is not None else "Not reported"
        if zh:
            return prefix + f"按请求量排名第一的是 {label} ({first.count:,})。", "data.items.0"
        return (prefix + f"first by request count: {label} ({first.count:,}).", "data.items.0")
    if zh:
        grain = {"daily": "日", "weekly": "周", "monthly": "月"}[data.granularity]
        return prefix + f"下方为按{grain}统计的请求量。", "data.items"
    return prefix + f"{data.granularity} observed requests are shown below.", "data.items"


def render(
    question: Question,
    results: list[Evidence],
    execution: Execution,
    status: Status,
    final: str | None = None,
    explanation: str | None = None,
) -> Answer:
    zh = chinese(question)
    interpretation = None
    history = list(question.history)
    actions: list[Action] = []
    refs: list[str] = []
    lines: list[str] = []
    if status in USABLE:
        usable = [r for r in results if r.status in USABLE]
        scoped = [r for r in usable if r.scope]
        if execution.provider == "deepseek" and not execution.fallback:
            interpretation = interpret(question, results, explanation, execution)
        for item in scoped or usable:
            line, path = describe(item, zh)
            refs.append(f"{item.query_id}#{path}")
            lines.append(f"[{item.query_id.split(':')[-1]}] {line}")
            if item.scope and item.tool_name != "get_data_coverage" and item.data:
                history.append(
                    Context(
                        scope=item.scope,
                        comparison=execution.run_id
                        if sum(e.tool_name == "get_area_summary" for e in scoped) == 2
                        else None,
                        tool_name=item.tool_name,
                        dimension=item.data.dimension,
                        limit=item.data.limit,
                        granularity=item.data.granularity,
                    )
                )
                if status != "partial" and item.coverage.status == "complete":
                    for page in ("explore", "quick-analysis"):
                        actions.append(Action(query_id=item.query_id, page=page))
    elif final == "LIMIT":
        lines.append(
            "请选择 1 到 20 之间的排名数量。" if zh else "Choose a ranking limit from 1 to 20."
        )
    elif zh:
        lines.append(ZH.get(final, ZH[status]) if status == "clarify" else ZH[status])
    else:
        lines.append(
            CLARIFICATIONS.get(final, MESSAGES[status]) if status == "clarify" else MESSAGES[status]
        )
    text = "\n".join(lines)
    if len(text) > 4096:
        execution.exhausted = "size"
        return render(question, [], execution, "budget_exhausted")
    if status in USABLE and history != question.history:
        history = [ctx.model_copy() for ctx in history[-2:]]
        for i, ctx in enumerate(history):
            ctx.proof = sign(history, i)
    return Answer(
        status=status,
        answer=text,
        interpretation=interpretation,
        references=refs,
        evidence=results,
        actions=actions,
        history=history[-2:],
        execution=execution,
    )
