"""Provider-independent interpretation of explicit changes to a verified analytical state."""

import re
import unicodedata
from dataclasses import dataclass

from backend.app.ai.contracts import (
    Analysis,
    Context,
    Dates,
    Dimension,
    Evidence,
    Grain,
    Metric,
    Pending,
    Place,
    Question,
    Status,
)
from backend.app.ai.geography import (
    NUMBERS,
    WORDS,
    Mentions,
    candidates,
    district_pair,
    extract,
    resolve_area,
)
from backend.app.ai.periods import MONTH, RELATIVE, Period, period

METRICS: dict[str, Metric] = {
    "get_area_summary": "summary",
    "get_grouped_statistics": "ranking",
    "get_request_trend": "trend",
    "get_closure_statistics": "closure",
    "get_data_coverage": "coverage",
}
TOOLS = {metric: name for name, metric in METRICS.items()}
COMPARE = re.compile(r"\b(?:compare|versus|vs|both areas|comparison)\b|比较|对比|各有", re.I)
RANK = re.compile(
    r"\b(?:top|limit)\s*(-?\d+(?:\.\d+)?)|前\s*([一二三四五六七八九十\d]+)(?![个天年月周])|"
    r"\b(?:top|which|first) (" + "|".join(WORDS) + r")\b",
    re.I,
)
CATEGORIES = {
    "noise": r"\bnoise\b|噪声|噪音",
    "heat": r"\b(?:heating|heat)\b|供暖",
    "illegal parking": r"\billegal parking\b|违[法章]停车",
    "graffiti": r"\bgraffiti\b|涂鸦",
}
GRAINS: dict[Grain, str] = {
    "daily": r"daily|each day|per day|by day|每天|每日|按日|逐日",
    "weekly": r"weekly|each week|per week|by week|每周|按周|逐周",
    "monthly": r"monthly|each month|per month|by month|每月|逐月|按月",
}
DIMENSIONS: dict[Dimension, str] = {
    "agencies": r"agenc|机构|部门",
    "boroughs": r"boroughs|by borough|各行政区",
    "districts": r"districts|by district|各社区区",
    "problems": r"problem|categor|问题|类别|分类|各类",
}


def committed(history: list[Context]) -> Analysis:
    """Last successful turn, not necessarily the last two rows of history."""
    if not history:
        return Analysis()
    last = history[-1]
    same = [h for h in history if h.comparison == last.comparison] if last.comparison else [last]
    return Analysis(
        places=tuple(place(h) for h in same),
        dates=Dates(start=last.scope.start, end_inclusive=last.scope.end_inclusive),
        category_label=last.scope.category_label,
        metric=METRICS.get(last.tool_name),
        dimension=last.dimension,
        limit=last.limit,
        granularity=last.granularity,
    )


def place(ctx: Context) -> Place:
    return Place(borough=ctx.scope.borough, district=ctx.scope.district)


def problem_term(text: str) -> str | None:
    explicit = re.search(r'(?:problem|category|label|类别)\s*["“]([^"”\n]+)["”]', text)
    if explicit:
        return explicit[1]
    if text.startswith("resolve problem "):
        return text.removeprefix("resolve problem ").strip("?")
    exact = re.search(
        r"\b(?:noise - (?:residential|commercial|park|vehicle|helicopter|house of worship|"
        r"street/sidewalk)|heat/hot water)\b",
        text,
    )
    if exact:
        return exact[0]
    term = next((name for name, pattern in CATEGORIES.items() if re.search(pattern, text)), None)
    if term:
        return term
    modifier = re.search(
        r"\b(?:how many|count|number of) (?:311 )?([a-z /-]+?) (?:requests?|complaints?)\b",
        text,
    )
    if (
        modifier
        and not resolve_area(modifier[1])
        and modifier[1]
        not in {
            "service",
            "total",
            "total service",
            "reported",
            "all",
            "citywide",
            "all service",
        }
    ):
        return modifier[1]
    return None


def unknown_area(text: str) -> str | None:
    """A recognizable unsupported place phrase is never permission for citywide totals."""
    if re.search(
        r"\b(?:downtown|uptown|midtown|lower|upper|central|northern|southern|eastern|western)"
        r"\s+(?:brooklyn|bronx|manhattan|queens|staten island)\b",
        text,
    ):
        return "unsupported subarea"
    for match in re.finditer(
        r"\b(?:in|for|about) (?:the )?([a-z][a-z ]*?)(?= in | during | on | from |[?.,]|$)",
        text,
    ):
        phrase = match[1].strip()
        # Only skip a complete temporal or scope modifier. Keep scanning for any
        # separate unsupported place; interpret() still requires the right anchor.
        if RELATIVE.fullmatch(phrase) or phrase in {"whole borough", "entire borough"}:
            continue
        if not phrase or re.match(
            MONTH + r"|(?:that|this|all|each|same|my|the|previous|next|last|both|each|another|"
            r"requests?|complaints?|reports?|categories|problems?|agencies|districts?|closure|"
            r"service|a |an |daily|weekly|monthly|median|recorded|count|top|rank)\b",
            phrase,
        ):
            continue
        if extract(phrase) == Mentions() and not problem_term(phrase):
            return phrase
    return None


@dataclass(frozen=True)
class Changes:
    area: Mentions
    period: Period
    metric: Metric | None
    dimension: Dimension | None
    grain: Grain | None
    limit: int | None
    problem: str | None
    clear_problem: bool
    clear_district: bool
    compare: bool
    unknown_place: str | None


def changes(text: str, base: Analysis) -> Changes:
    grain = next((g for g, p in GRAINS.items() if re.search(p, text)), None)
    dimension = next((d for d, p in DIMENSIONS.items() if re.search(p, text)), None)
    compare = bool(COMPARE.search(text))
    limit = None
    if m := RANK.search(text):
        value = m[1] or m[2] or m[3]
        limit = int(value) if value.isdecimal() else NUMBERS.get(value, WORDS.get(value, 0))
        if m[3] and re.match(r"[- ](?:" + "|".join(WORDS) + r")\b", text[m.end() :]):
            limit = 0
    elif m := re.search(r"\b(?:first |which )?(\d+) (?:most common|leading|top)\b", text):
        limit = int(m[1])
    elif re.search(r"\btop (?:thirty|forty|fifty|sixty|seventy|eighty|ninety|hundred)\b", text):
        limit = 0
    elif re.search(r"\bleading\b|most common (?:problem|category)\b|最常见的问题|排名第一", text):
        limit = 1
    metric: Metric | None = None
    if re.search(r"clos(?:e|ure)|median|eligible|结案|办结|关闭|中位", text):
        metric = "closure"
    elif grain or re.search(r"trend|time series|趋势", text):
        metric = "trend"
    elif limit is not None or re.search(
        r"\b(?:rank|ranking|most common|by (?:problem|agency|category|borough|district)|"
        r"which (?:\w+ )?(?:agencies|boroughs|districts|problem|categories))\b|"
        r"排名|排序|主要.*问题|分组",
        text,
    ):
        metric = "ranking"
    elif compare or re.search(
        r"how many|count|volume|summary|tally|total|总数|多少|几条|汇总|总量|不分类|不分组", text
    ):
        metric = "summary"
    elif re.search(r"cover|available|complete month|覆盖|完整", text):
        metric = "coverage"
    elif re.search(r"requests?|complaints?|reports?|请求|投诉", text):
        metric = "summary"
    clearing = bool(
        re.search(
            r"all (?:problems|categories|types)|(?:remove|clear|without) (?:the )?"
            r"(?:problem|category|filter)|全部类别|所有类别|取消(?:问题|类别)筛选|不限类别",
            text,
        )
    )
    return Changes(
        extract(text),
        period(text, base.dates),
        metric,
        dimension,
        grain,
        limit,
        problem_term(text),
        clearing,
        bool(
            re.search(
                r"(?:whole|entire) borough|(?:remove|clear) (?:the )?district|整个行政区|取消区号",
                text,
            )
        ),
        compare,
        unknown_area(text),
    )


@dataclass(frozen=True)
class Intent:
    previous: Analysis
    delta: Changes
    draft: Analysis
    pending: Pending | None = None
    refusal: Status | None = None
    discovery: str | None = None
    resumed: bool = False

    def verified_label(self, evidence: list[Evidence]) -> str | None:
        if not self.discovery:
            return self.draft.category_label
        for e in reversed(evidence):
            if e.tool_name == "resolve_problem" and e.status == "success" and e.data:
                return e.data.labels[0]
        return None


def interpret(question: Question) -> Intent:
    text = unicodedata.normalize("NFKC", question.message).strip().lower()
    previous = committed(question.history)
    if question.attempted:
        previous = Analysis.model_validate(
            question.attempted.intent.model_dump(include=set(Analysis.model_fields))
        )
    pending = question.pending
    delta = changes(text, previous)
    # An independent new request supersedes the pending draft. A slot answer resumes
    # it even when an older successful analysis exists. Never persist arbitrary text.
    selected = None
    if pending:
        selected = next(
            (v for v in pending.options if v.casefold() == text.strip(".?!。？！ ")), None
        )
        # A new date alone must not resolve an unanswered area or problem by
        # reverting to an older success. A self-contained new scope can supersede it.
        independent = (
            delta.metric
            and delta.period.source == "explicit"
            and (
                delta.area.city or delta.area.parents or delta.area.numbers or not question.history
            )
        )
        if not selected and (
            independent
            or (
                question.history
                and pending.needs == "limit"
                and not (text.isdecimal() or delta.limit is not None)
                and delta.metric
                and delta.metric != "ranking"
            )
        ):
            pending = None
    base = pending.draft if pending else previous
    if pending:
        delta = changes(text, base)
    area = delta.area
    if pending and pending.board and not area.numbers:
        area = Mentions(area.parents, (pending.board,), area.city)
    parents = base.places[0].borough if len(base.places) == 1 else None
    options = candidates(area, None if area.city else parents)
    numbers = area.numbers
    places = tuple(options) if len(options) <= 2 else ()
    metric = delta.metric or base.metric
    if not pending and not (
        delta.metric
        or delta.problem
        or delta.clear_problem
        or delta.clear_district
        or delta.dimension
        or area != Mentions()
        or delta.period.source not in {"inherited", "missing"}
        or re.search(r"\b(?:repeat|same|again|those)\b|同一|相同|再来", text)
    ):
        metric = None  # unrelated prose must not re-execute the last query
    needs = None
    refusal = None
    if delta.compare and numbers:
        places = district_pair(text)
    elif numbers and len(options) != 1:
        places = ()
        needs = "area"
        refusal = "ambiguous_area" if len(options) > 1 else "clarify"
    elif (
        len(options) > 2
        or delta.unknown_place
        or ((area.parents or numbers) and re.search(r"city[- ]?wide|全市", text))
    ):
        places = ()
        needs, refusal = "area", "clarify"
    elif delta.clear_district and not places:
        if parents:
            places = (Place(borough=parents),)
        else:
            needs, refusal = "area", "clarify"
    elif not places:
        places = base.places or (Place(),)
    if delta.compare and not area.parents and not numbers:
        places = (
            base.places
            if question.attempted or pending
            else tuple(place(ctx) for ctx in question.history)
        )
        if len(places) == 2 and not (question.attempted or pending):
            first, second = [ctx.scope for ctx in question.history]
            if delta.period.source == "inherited" and (first.start, first.end_inclusive) != (
                second.start,
                second.end_inclusive,
            ):
                needs, refusal = "dates", "clarify"
            if (
                not (delta.problem or delta.clear_problem)
                and first.category_label != second.category_label
            ):
                needs, refusal = "problem", "clarify"
    if delta.compare and (len(places) != 2 or places[0] == places[1]):
        needs, refusal = "area", "clarify"
    if len(places) > 1 and (metric != "summary" or (area.parents and not delta.compare)):
        needs, refusal = "area", "clarify"
    if (
        not pending
        and not question.history
        and not question.attempted
        and not (area.parents or area.city or numbers)
        and re.search(
            r"\b(?:there|those areas|that district|same (?:place|borough|area)|what about)\b|"
            r"这个区|同一个区|那里|换成",
            text,
        )
    ):
        needs, refusal = "area", "clarify"
    if (
        len(places) > 1
        and not (area.parents or numbers or delta.compare)
        and re.search(
            r"\b(?:there|that (?:area|district|borough)|one of them|this area)\b|"
            r"这个区|该区|那里|其中一个",
            text,
        )
    ):
        places = ()
        needs, refusal = "area", "clarify"
    if pending and pending.needs == "area" and not (area.parents or area.city or numbers):
        needs, refusal = "area", "clarify"
    if pending and pending.needs == "dates" and delta.period.source not in {"relative", "explicit"}:
        needs, refusal = "dates", "clarify"
    if pending and pending.needs == "metric" and not delta.metric:
        needs, refusal = "metric", "clarify"
    category = base.category_label
    discovery = delta.problem or (pending.discovery if pending else None)
    if selected:
        category, discovery = selected, None
    elif delta.clear_problem:
        category, discovery = None, None
    elif discovery:
        category = None
    elif pending and pending.needs == "problem":
        needs, refusal = "problem", "clarify"
    if sum(bool(re.search(pattern, text)) for pattern in CATEGORIES.values()) > 1 or re.search(
        r"\b(?:except|excluding|exclude)\b|排除|不包括", text
    ):
        needs, refusal = "problem", "clarify"
        discovery = None
    limit = dimension = grain = None
    if metric == "ranking":
        dimension = delta.dimension or base.dimension or "problems"
        limit = delta.limit if delta.limit is not None else base.limit or 5
        if pending and pending.needs == "limit" and text.isdecimal():
            limit = int(text)
        if not 1 <= limit <= 20:
            limit = None
            needs, refusal = "limit", "invalid_parameters"
        elif pending and pending.needs == "limit" and not (text.isdecimal() or delta.limit):
            needs, refusal = "limit", "clarify"
        if dimension == "districts" and (not places or not places[0].borough or places[0].district):
            needs, refusal = "area", "clarify"
        if dimension == "boroughs" and any(p.borough for p in places):
            if area.parents:
                needs, refusal = "area", "clarify"
            else:
                places = (Place(),)
    if metric == "trend":
        grain = delta.grain or base.granularity or "monthly"
    if not needs and re.search(
        r"\b(?:total|summary|count)\b.*\b(?:and|plus) (?:a |the )?"
        r"(?:daily|weekly|monthly|trend|top|rank|median)\b|"
        r"\b(?:trend|ranking|median)\b.*\b(?:and|plus) (?:a |the )?"
        r"(?:total|summary|ranking|trend)\b|"
        r"(?:总数|总量).*(?:以及|和|并).*(?:趋势|排名|中位数)",
        text,
    ):
        needs, refusal = "metric", "clarify"
    if not delta.period.dates and not needs and metric:
        needs, refusal = "dates", "clarify"
    draft = Analysis(
        places=places,
        dates=delta.period.dates,
        category_label=category,
        metric=metric,
        dimension=dimension,
        limit=limit,
        granularity=grain,
    )
    unresolved = None
    if needs:
        board = numbers[0] if len(numbers) == 1 and 1 <= numbers[0] <= 18 else None
        unresolved = Pending(
            needs=needs,
            draft=draft,
            board=board if refusal == "ambiguous_area" else None,
            discovery=discovery if discovery and len(discovery) <= 100 else None,
            options=pending.options if pending and needs == "problem" else [],
        )
    return Intent(previous, delta, draft, unresolved, refusal, discovery, bool(pending))
