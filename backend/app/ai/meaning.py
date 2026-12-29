"""Independent, partial requirements. Missing constraints give the analyst discretion.

These are user-side invariants, not a plan. In particular a range with two endpoints
is not itself a baseline/target pair, nor is a pair necessarily disjoint.
"""

import calendar
import re
from datetime import date, timedelta
from typing import Literal

from backend.app.ai import temporal
from backend.app.ai.catalog import AGENCIES, CATEGORIES, HPD_CONCEPTS, METADATA
from backend.app.ai.contracts import Dates
from backend.app.ai.geography import NUMBERS, PublicArea, candidates, extract
from backend.app.ai.periods import MONTHS, interval, period
from backend.app.ai.semantic import TIME, InvalidAction, Query, Table
from backend.app.schemas.geography import DISTRICTS
from backend.app.schemas.query import Parameters

DEFAULT = Dates(start=METADATA["complete"][0], end_inclusive=METADATA["complete"][1])
FACETS = ("boroughs", "districts", "categories", "exclude", "agencies")
PARKING = METADATA["related_labels"]["parking"]
CHANGE = re.compile(
    r"\b(?:from .+ to .+ (?:change|growth)|versus|vs\.?|compared? (?:to|with)|difference|"
    r"change[ds]?|increas\w*|growth|declin\w*|decreas\w*|rose|rise|fell|fall|drop|jump|"
    r"movement|shift\w*|contribut\w*|month.over.month|mom|qoq|yoy|quarter.over.quarter)\b|"
    r"环比|同比|差异|变化|变动|上升|增长|下降|增量|增幅|涨幅|降幅|贡献|分别|对比|相比|→",
    re.I,
)
CUMULATIVE = re.compile(
    r"cumulative|year.to.date|\bytd\b|through .+ combined|累计|累积|合计|总和", re.I
)
COMPARE = re.compile(r"\b(?:versus|vs\.?|compared? (?:to|with)|against)\b|对比|相比|→", re.I)
TOKEN = re.compile(
    r"(?P<iso>20\d\d-\d\d-\d\d)|(?P<ym>20\d\d-\d\d)(?!\d)|"
    r"(?<!\d)(?P<zh_from>\d{1,2})\s*[-–—至到~]\s*(?P<zh_to>\d{1,2})\s*月(?!\s*\d{1,2}[日号])|"
    r"(?P<zh>[一二三四五六七八九十\d]{1,2})\s*月(?!\s*\d{1,2}[日号])|"
    r"(?<![a-z])(?P<en>" + "|".join(sorted(MONTHS, key=len, reverse=True)) + r")(?![a-z])|"
    r"(?P<half>[上下]半年|\bh[12]\b|\b(?:first|second) half(?= (?:of )?20\d\d))|"
    r"(?<![a-z])q(?P<q>[1-4])\b|第?(?P<qz>[一二三四1234])季度|"
    r"(?P<qe>first|second|third|fourth|[1-4](?:st|nd|rd|th)) quarter",
    re.I,
)


class Comparison(Parameters):
    kind: Literal[
        "period", "period_cumulative", "cumulative_cumulative", "subset", "mom", "qoq", "yoy"
    ]
    before: Dates
    after: Dates
    overlap: bool


def window(q: Dates) -> Dates:
    return Dates(start=q.start, end_inclusive=q.end_inclusive)


def join(a: Dates, b: Dates) -> Dates:
    return Dates(start=min(a.start, b.start), end_inclusive=max(a.end_inclusive, b.end_inclusive))


def pair(a: Dates, b: Dates, kind: str = "period") -> Comparison:
    overlap = a.start <= b.end_inclusive and b.start <= a.end_inclusive
    if (
        overlap
        and kind == "period"
        and (
            a.start <= b.start
            and b.end_inclusive <= a.end_inclusive
            or b.start <= a.start
            and a.end_inclusive <= b.end_inclusive
        )
    ):
        kind = "subset"
    return Comparison(kind=kind, before=a, after=b, overlap=overlap)


def calendar_span(year: int, month: int, size: int = 1) -> Dates:
    last = month + size - 1
    return interval(date(year, month, 1), date(year, last, calendar.monthrange(year, last)[1]))


def calendar_terms(text: str) -> list[tuple[int, int, Dates, str]]:
    """Ordered, whole calendar units. Leave partial days to the stricter date parser."""
    matches = list(TOKEN.finditer(text.lower()))
    years = temporal.years(text)
    if any(m["half"] for m in matches) and (
        not years or re.search(r"财年|\b(?:FY|fiscal)\b", text, re.I)
    ):
        return []  # No implicit year, and no mapping of fiscal halves to calendar halves.
    if matches and not years and DEFAULT.start[:4] != DEFAULT.end_inclusive[:4]:
        # A bare month is not anchored by a multi-year dataset. Preserve the
        # user's investigation context instead of imposing a historical year.
        return []
    if not years:
        years = [int(DEFAULT.start[:4])]
    terms = []
    for i, m in enumerate(matches):
        # Ordered date ranges can have one year per two endpoints.
        year = years[i * len(years) // len(matches)]
        grain = "month"
        if m["iso"]:
            span = Dates(start=m[0], end_inclusive=m[0])
            grain = "day"
        elif m["ym"]:
            span = calendar_span(int(m[0][:4]), int(m[0][5:]))
        elif m["half"]:
            first = 1 if m["half"] in {"上半年", "h1", "first half"} else 7
            span = calendar_span(year, first, 6)
            grain = "half"
        elif m["zh_from"]:
            first, last = int(m["zh_from"]), int(m["zh_to"])
            if first > last:
                raise ValueError("Ambiguous cross-year range")
            span = calendar_span(year, first, last - first + 1)
            grain = "range"
        elif m["en"] or m["zh"]:
            if m[0] == "may" and re.match(
                r"\s+(?:be|have|not|explain|reflect|cause|differ)\b", text[m.end() :], re.I
            ):
                continue
            n = MONTHS.get(m["en"]) if m["en"] else int(NUMBERS.get(m["zh"], m["zh"]))
            span = calendar_span(year, n)
        else:
            grain = "quarter"
            raw = m["q"] or m["qz"] or m["qe"]
            n = {"first": 1, "second": 2, "third": 3, "fourth": 4, **NUMBERS}.get(raw)
            span = calendar_span(year, 3 * (n or int(raw[0])) - 2, 3)
        terms.append((m.start(), m.end(), span, grain))
    return terms


def year_scope(
    text: str, terms: list[tuple[int, int, Dates, str]]
) -> tuple[Dates | None, Comparison | None] | None:
    """Constrain plain calendar years, not seasons, fiscal/survey years or budgets."""
    if (
        not temporal.research()
        or len(terms) > 1
        or re.search(
            r"\b(?:ACS|FY|HUD|SAFMR|winter|spring|summer|autumn|fall|season|half|through|since|until|before|after)\b|"
            r"财年|季度以来|[春夏秋冬][季天]|供暖季|半年|截至\d|至今|以来|之前|之后|\d[日号]",
            text,
            re.I,
        )
        and not temporal.YTD.search(text)
    ):
        return None
    years = sorted(set(temporal.years(text)))
    if temporal.YTD.search(text) and (not years or (len(years) == 1 and temporal.YOY.search(text))):
        years = sorted({*years, temporal.today().year})
    if not 1 <= len(years) <= 2:
        return None
    if (
        len(years) == 1
        and not terms
        and (temporal.YOY.search(text) or re.search(r"改善|恶化|improved?|worsened?", text, re.I))
    ):
        years.insert(0, years[0] - 1)
    if terms:
        # '2025 and 2026 Q1' or '今年1–11月与去年同期'. Never rewrite an exact day.
        if len(years) != 2 or terms[0][3] == "day" or re.search(r"\d{4}-\d\d", text):
            return None
        span = terms[0][2]
        first, last = int(span.start[5:7]), int(span.end_inclusive[5:7])
        return None, pair(*(calendar_span(y, first, last - first + 1) for y in years), "yoy")
    if re.search(r"\b(?:rent|rents|asking|zori)\b|租金|挂牌", text, re.I) and not re.search(
        r"311|HPD|投诉|违规|天气|requests?|violations?|weather", text, re.I
    ):
        return None  # market selectors are bound by rental_scope
    end = temporal.reconciled_end(text)
    if not end:
        return None
    last = end.month if end.year == years[-1] else 12
    explicit_full = re.search(r"全年|整年|full (?:calendar )?year", text, re.I)
    if len(years) == 1:
        return calendar_span(years[0], 1, 12 if explicit_full else last), None
    if re.search(
        r"20\d\d年?\s*(?:至|到|[-–—]|to|through)\s*20\d\d", text, re.I
    ) and not CHANGE.search(text):
        return join(calendar_span(years[0], 1), calendar_span(years[1], 1, last)), None
    return None, pair(*(calendar_span(y, 1, last) for y in years), "yoy")


def _dates(text: str) -> tuple[Dates | None, Comparison | None]:
    terms = calendar_terms(text)
    if any(grain == "half" for _, _, _, grain in terms) and re.search(
        r"\b(?:since|before|after|until|through|as of)\b|截至|半年(?:以来|[之以]?[前后])",
        text,
        re.I,
    ):
        return None, None  # A boundary isn't an instruction to measure the half itself.
    if scope := year_scope(text, terms):
        return scope
    simple = period(text, DEFAULT)
    single = simple.dates if simple.source == "explicit" else None
    if not terms or re.search(
        r"\b(?:" + "|".join(MONTHS) + r")\s+\d{1,2}(?!\d)|\d[日号]", text, re.I
    ):
        return single, None
    if len(terms) == 1:
        a = terms[0][2]
        if temporal.YOY.search(text) and terms[0][3] != "day":
            first, last = int(a.start[5:7]), int(a.end_inclusive[5:7])
            return None, pair(
                calendar_span(int(a.start[:4]) - 1, first, last - first + 1), a, "yoy"
            )
        if terms[0][3] in {"range", "half"}:
            return a, None
        if re.search(r"month.over.month|quarter.over.quarter|环比|\b(?:mom|qoq)\b", text, re.I):
            prev = date.fromisoformat(a.start) - timedelta(days=1)
            q = terms[0][3] == "quarter"
            return None, pair(
                calendar_span(prev.year, prev.month - (2 if q else 0), 3 if q else 1),
                a,
                "qoq" if q else "mom",
            )
        if re.search(
            r"\b(?:since|before|after|until|through|as of|last week of)\b|以来|之前|"
            r"上旬|下旬|至今|截至",
            text,
            re.I,
        ):
            return single, None
        return single or a, None
    gaps = [text[a[1] : b[0]] for a, b in zip(terms, terms[1:], strict=False)]
    cumulative = bool(CUMULATIVE.search(text)) and not re.search(
        r"not (?:the )?cumulative|不要累计|不是累计|并非累计|非累计", text, re.I
    )
    if re.search(r"单月|separate months|individual months|not combined", text, re.I):
        cumulative = False
    # A repeated baseline in 'relative to ...' does not introduce a third period.
    if (
        len(terms) == 3
        and terms[2][2] in (terms[0][2], terms[1][2])
        and re.search(
            r"relative to|baseline|as (?:the )?base|基期|为基准", text[terms[1][1] :], re.I
        )
    ):
        terms = terms[:2]
        gaps = gaps[:1]
    if len(terms) == 3 and re.search("[。？！;?!]", gaps[0]) and CHANGE.search(text[terms[1][0] :]):
        return _dates(text[terms[1][0] :])
    # A contiguous list of monthly buckets (e.g. April, May and June) is
    # a series, not an April–May baseline versus June.
    if (
        len(terms) >= 3
        and all(t[3] == "month" for t in terms)
        and all(re.fullmatch(r"[\s,，、]*(?:and|与|和)?\s*", gap, re.I) for gap in gaps)
        and all(
            date.fromisoformat(a[2].end_inclusive) + timedelta(days=1)
            == date.fromisoformat(b[2].start)
            for a, b in zip(terms, terms[1:], strict=False)
        )
    ):
        return join(terms[0][2], terms[-1][2]), None
    if len(terms) in (3, 4):
        boundaries = [
            i
            for i, gap in enumerate(gaps, 1)
            if COMPARE.search(gap) or re.search(r"与|和|\b(?:and|with|vs)\b", gap, re.I)
        ]
        if len(terms) == 4 and (
            boundaries == [2] or CHANGE.search(text) or re.search(r"compare|比较", text, re.I)
        ):
            split = 2
        elif len(boundaries) == 1:
            split = boundaries[0]
        else:
            return None, None
        a, b = join(terms[0][2], terms[split - 1][2]), join(terms[split][2], terms[-1][2])
        if a == b:
            return None, None
        if (
            temporal.research()
            and a.start[4:] == b.start[4:]
            and a.end_inclusive[4:] == b.end_inclusive[4:]
            and not re.search(r"baseline|为基准|作基期", text, re.I)
        ):
            return None, pair(*sorted((a, b), key=lambda s: s.start), "yoy")
        return None, pair(
            a,
            b,
            ("cumulative_cumulative" if len(terms) == 4 else "period_cumulative")
            if cumulative
            else "period",
        )
    if len(terms) != 2:
        # A user may describe an earlier error before stating the new pair.
        for clause in reversed(re.split("[。？！；，;?!]", text)):
            if clause != text and len(calendar_terms(clause)) == 2 and CHANGE.search(clause):
                return _dates(clause)
        return None, None
    a, b = terms[0][2], terms[1][2]
    # A single contiguous month range shared by two years is one window per
    # year, not one endpoint in each year. Rebuild last days (including leap years).
    if (
        terms[0][3] == terms[1][3] == "month"
        and not re.search(r"20\d\d-\d\d", text)
        and re.fullmatch(r"\s*(?:[-–—~至到]|to|through)\s*", gaps[0], re.I)
    ):
        years = sorted(set(temporal.years(text)))
        if len(years) == 1 and temporal.YOY.search(text):
            years.insert(0, years[0] - 1)
        first, last = int(a.start[5:7]), int(b.start[5:7])
        if len(years) == 2 and first <= last and (CHANGE.search(text) or temporal.YOY.search(text)):
            return None, pair(*(calendar_span(y, first, last - first + 1) for y in years), "yoy")
    if a == b:
        return a, None
    if terms[0][3] == "day" and terms[1][3] == "day" and not COMPARE.search(gaps[0]):
        return single, None
    # Comparing groups over a range retains the interior periods. An explicit
    # endpoint comparison or a shared year-over-year range has its own semantics.
    if (
        terms[0][3] == terms[1][3]
        and a.start < b.start
        and re.fullmatch(r"\s*(?:[-–—~至到]|to|through)\s*", gaps[0], re.I)
        and not (cumulative or temporal.YOY.search(text))
        and re.search(
            r"按月|分月|每个?月|逐月|逐季|按季|按周|逐周|每周|逐年|按年|趋势|"
            r"\b(?:monthly|weekly|quarterly|yearly|trend|each (?:month|week|year)|"
            r"every (?:month|week|year)|month by month)\b",
            text,
            re.I,
        )
        and not re.search(r"首尾|首末|两端|endpoints|first and last", text, re.I)
    ):
        return join(a, b), None
    separate = re.search(r"\b(?:and|with)\b|与|和|、|对|versus|vs", gaps[0], re.I)
    comparison_text = re.sub(r"\bchange (?:to|the (?:period|dates?) to)\b", "", text, flags=re.I)
    if not CHANGE.search(comparison_text) and not (
        (separate or re.search(r"\bto\b|到|至", gaps[0], re.I))
        and re.search(r"compare|between|比较|差别", text, re.I)
    ):
        return single or (join(a, b) if not separate else None), None
    if cumulative and not (
        a.start[:4] != b.start[:4]
        and a.start[4:] == b.start[4:]
        and a.end_inclusive[4:] == b.end_inclusive[4:]
        and terms[0][3] == terms[1][3] == "quarter"
    ):
        if re.search(r"ytd|year.to.date|年初", text, re.I):
            a = Dates(start=a.start[:4] + "-01-01", end_inclusive=a.end_inclusive)
            b = Dates(start=b.start[:4] + "-01-01", end_inclusive=b.end_inclusive)
            return None, pair(a, b, "cumulative_cumulative")
        return None, pair(a, join(a, b), "period_cumulative")
    if (
        a.start[:4] != b.start[:4]
        and a.start[4:] == b.start[4:]
        and a.end_inclusive[4:] == b.end_inclusive[4:]
    ):
        # '2026 vs 2025' names the target first. Keep chronological direction
        # unless the reader explicitly states a reverse baseline.
        if not re.search(r"baseline|为基准|作基期|相较于|compared (?:with|to)", text, re.I):
            a, b = sorted((a, b), key=lambda s: s.start)
        elif re.search(r"compared (?:with|to)|相较于", gaps[0], re.I):
            a, b = b, a
    elif re.search(r"compared (?:with|to)|相较于|比起|较上", gaps[0], re.I) or (
        re.search("比", gaps[0]) and "对比" not in gaps[0]
    ):
        a, b = b, a
    adjacent = date.fromisoformat(a.end_inclusive) + timedelta(days=1) == date.fromisoformat(
        b.start
    )
    kind = "period"
    if terms[0][3] == terms[1][3]:
        if a.start[4:] == b.start[4:] and int(b.start[:4]) - int(a.start[:4]) == 1:
            kind = "yoy"
        elif adjacent:
            kind = {"quarter": "qoq", "month": "mom"}.get(terms[0][3], kind)
    return None, pair(a, b, kind)


def dates(text: str) -> tuple[Dates | None, Comparison | None]:
    try:
        return _dates(text)
    except (ValueError, OverflowError):
        return None, None


# Exact multiword catalog labels and unambiguous aliases. Ordinary words such
# as 'general', 'lead' and 'noise' alone are not hard filters.
ALIASES = {
    "住宅噪音": "Noise - Residential",
    "住宅噪声": "Noise - Residential",
    "居民噪音": "Noise - Residential",
    "residential noise": "Noise - Residential",
    "违章停车": "Illegal Parking",
    "违规停车": "Illegal Parking",
    "非法停车": "Illegal Parking",
    "废弃车辆": "Abandoned Vehicle",
    "废弃汽车": "Abandoned Vehicle",
    "堵塞车道": "Blocked Driveway",
    "非住宅供暖": "Non-Residential Heat",
    "车辆噪音": "Noise - Vehicle",
    "车辆噪声": "Noise - Vehicle",
    "商业噪音": "Noise - Commercial",
    "公园噪音": "Noise - Park",
    "街道及人行道噪音": "Noise - Street/Sidewalk",
    "街边噪音": "Noise - Street/Sidewalk",
    "街头噪声": "Noise - Street/Sidewalk",
    "漏水": "WATER LEAK",
    "不卫生状况": "UNSANITARY CONDITION",
    "供暖及热水": "HEAT/HOT WATER",
    "油漆及抹灰": "PAINT/PLASTER",
    "楼外环境": "OUTSIDE BUILDING",
    "鼠患": "Rodent",
    "路面状况": "Street Condition",
}
ALIASES = {alias: label for alias, label in ALIASES.items() if label in CATEGORIES}
LABELS = {
    c.lower(): c
    for c in CATEGORIES
    if len(c) >= 4
    and c.casefold() not in {"general", "lead", "plant", "safety", "noise", "unspecified"}
} | ALIASES


def issue_labels(values: list[str], message: str) -> list[str]:
    """Include casing changes, not broader categories such as nonresidential heat."""
    if (
        not temporal.research()
        or not values
        or re.search(
            r"区分大小写|精确标签|原始标签|仅大写|仅小写|"
            r"exact (?:label|category)|case.sensitive|uppercase only",
            message,
            re.I,
        )
    ):
        return values
    names = {v.casefold() for v in values} & HPD_CONCEPTS
    return list(dict.fromkeys([*values, *(v for v in CATEGORIES if v.casefold() in names)]))


def named_issue(m: re.Match) -> str:
    return m[0] if m[0] in CATEGORIES else LABELS[m[0].lower()]


LABEL = re.compile(
    r"(?<![a-z])(?:"
    + "|".join(map(re.escape, sorted(LABELS, key=len, reverse=True)))
    + r")(?![a-z])",
    re.I,
)
EXCLUDE = re.compile(
    r"\b(?:exclud\w*|omit\w*|without|remov\w*|filter out|leave out|except)\b|"
    r"排除|剔除|去掉|不含|不计|扣除|不算",
    re.I,
)
RESET = re.compile(
    r"取消排除|恢复(?:所有|全部|停车)|不再排除|重新纳入|加回|解除排除|清除排除|"
    r"remove (?:the |all )?exclusions?|clear (?:the |all )?(?:exclusions?|filters?)|"
    r"include .+ again|add .+ back|restore .+|no exclusions?",
    re.I,
)
EDIT = re.compile(
    r"改成|改为|改查|改用|换成|只看|仅看|重新|再比较|保留|相同|沿用|还是|这次|扩展到|加上|"
    r"换到|加入|缩小|\b(?:instead|switch|change (?:to|the)|keep|retain|same|redo|repeat|"
    r"now (?:use|only)|restrict|extend|add|narrow|limit to)\b",
    re.I,
)
REFERENCE = re.compile(
    r"之前|早先|刚才|前面|回到|最早|最初|原来|前一个|上次|上面|刚刚|"
    r"\b(?:earlier|previously|previous(?! (?:day|week|month|quarter|year)\b)|back to|"
    r"original|initial|prior finding|first analysis|"
    r"last finding)\b",
    re.I,
)
CROSS = re.compile(
    r"两(?:个|次|项|组)(?:调查|分析|发现|结果|研究|口径)|这两者|两者的|"
    r"\b(?:both|two|previous and current) (?:investigations?|analyses|findings|topics|"
    r"studies|results|scopes)\b",
    re.I,
)
CHALLENGE = re.compile(
    r"核查|复核|核实|纠正|纠错|算错|有误|弄错|错了|不对|重新计算|重新查|重算|再查|"
    r"rerun|run again|query again|"
    r"\b(?:recheck|recalculate|recompute|verify (?:that|the|your)|incorrect|mistake|"
    r"wrong|double.check|correct (?:that|the|your))\b",
    re.I,
)
NEW = re.compile(
    r"换个?话题|新(?:的)?(?:话题|分析|调查|问题)|另一个问题|从头开始|"
    r"\b(?:new (?:topic|analysis|investigation|question)|start over|different topic)\b",
    re.I,
)


def supplied_example(text: str) -> bool:
    """A self-contained scenario need not inherit or request a NYC measurement."""
    return bool(
        re.search(
            r"假设|假如|举例|题设|给定|\b(?:suppose|hypothetical|imagine|assum(?:e|ing))\b",
            text,
            re.I,
        )
        and re.search(r"\d|百分之", re.sub(r"(?<!\d)(?:20\d\d|311)(?!\d)", "", text))
        and not REFERENCE.search(text)
        and not re.search(
            r"实测|实际|查出|\b(?:actual|observed|recorded|compare with)\b", text, re.I
        )
    )


def no_lookup(text: str) -> bool:
    return supplied_example(text) or bool(
        re.search(
            r"(?:不(?:用|要|必|需要?|必去)|别)(?:再)?(?:查库|查数据|查询|(?:访问|连接|使用|调用|读取|查阅|查找)(?:任何|本地)?\s*数据库)|"
            r"\b(?:no (?:data(?:base)? )?(?:lookup|query)|(?:do not|don't|without) "
            r"(?:query(?:ing)?|look(?:ing)? up|use the database|access(?:ing)? the database))\b",
            text,
            re.I,
        )
    )


class Objective(Parameters):
    places: list[PublicArea] = []
    city_only: bool = False
    period: Dates | None = None
    complete_month: Dates | None = None
    # A year in an otherwise unresolved edit is a constraint, not a date range.
    target_year: int | None = None
    comparison: Comparison | None = None
    boroughs: list[str] | None = None
    districts: list[int] | None = None
    categories: list[str] | None = None
    # A rate needs a numerator even for a rank or mix question where an ordinary
    # grouped table may need ALL categories for context.
    numerator: str | None = None
    exclude: list[str] | None = None
    agencies: list[str] | None = None
    grain: str | None = None
    denominator: Literal["local_mix", "all_categories", "net", "within_selection"] | None = None
    component: Literal["borough", "category", "district", "agency"] | None = None
    metric: (
        Literal[
            "share",
            "count",
            "daily",
            "share_delta",
            "change",
            "contribution",
            "closed_percent",
            "hours",
            "rank",
            "rank_delta",
        ]
        | None
    ) = None
    inherited: list[str] = []
    mode: Literal["new", "modify", "continue", "recall", "cross", "recheck", "discuss"] = "new"
    broad_exclusion: bool = False
    persistence: bool = False
    compare_history: bool = False
    # Materialized reads, not a lossy list of goals. Never replay a focus handle.
    remeasure: list[Query] = []

    def observations(self, tables: list[Table]) -> list[Table]:
        """A revision handle retains its query, not evidence for the edited request."""
        if self.mode == "modify" and not self.compare_history:
            return [t for t in tables if not t.reused]
        return tables

    def locate(self, places: list[PublicArea]) -> None:
        if not places:
            return
        self.places = places
        if "boroughs" in self.inherited:
            self.boroughs = []
        self.boroughs = list(dict.fromkeys([*(p.borough for p in places), *(self.boroughs or [])]))
        self.districts = (
            ([places[0].district] if places[0].district else [])
            if (len(places) == 1 and len(self.boroughs) == 1)
            else None
        )
        self.inherited = [k for k in self.inherited if k not in {"boroughs", "districts"}]

    def inherit(self, source: Query, text: str) -> None:
        for k in FACETS:
            if getattr(self, k) is None:
                setattr(self, k, list(getattr(source, k)))
                self.inherited.append(k)
        if (
            re.search(r"加入|加上|扩展到|\b(?:add|extend .* to|also include)\b", text, re.I)
            and self.boroughs
        ):
            self.boroughs = list(dict.fromkeys([*source.boroughs, *self.boroughs]))
        if (
            self.exclude
            and source.exclude
            and re.search(r"还要|同时|再(?:排除|去掉)|也排除|also|as well|too\b", text, re.I)
        ):
            self.exclude = list(dict.fromkeys([*source.exclude, *self.exclude]))
        if not self.period and not self.comparison and not self.target_year:
            if source.baseline:
                self.comparison = pair(source.baseline, window(source))
            else:
                self.period = window(source)
            self.inherited.append("period")
        if self.mode in {"modify", "recheck"}:
            if not self.grain and not self.comparison and not self.component:
                self.grain = next((g for g in source.group_by if g in TIME), None)
            if not self.denominator and source.all_categories_base:
                self.denominator = "all_categories"
            if not self.denominator and source.group_by == ["borough", "category"]:
                self.denominator = "local_mix"


def objective(text: str) -> Objective:
    span, comp = dates(text)
    o = Objective(period=span, comparison=comp)
    # A coverage question can also request a measurement on a different, complete
    # window. Don't collapse both proposals onto the named unfinished month.
    if (
        temporal.research()
        and span
        and temporal.event_sources(text) == {"311"}
        and re.search(
            r"(?:last|latest|most recent) (?:full|complete) month|"
            r"(?:最近|最后|上个?)的?(?:一个)?完整月",
            text,
            re.I,
        )
        and (end := temporal.reconciled_end(text))
        and end.isoformat() < span.start
    ):
        o.complete_month = calendar_span(end.year, end.month)
    o.persistence = bool(
        re.search(
            r"persist|stable|stability|hold(?:s)? (?:up|across)|持续|稳定|仍然成立|是否保持",
            text,
            re.I,
        )
    )
    o.compare_history = bool(
        re.search(
            r"之前|前后|相比|原来|如何变化|before|versus|against|original|how did", text, re.I
        )
    )
    area = extract(text)
    o.city_only = bool(
        re.search(r"全市|citywide|city-wide|NYC overall", text, re.I)
        and not (
            area.parents
            or area.numbers
            or re.search(r"行政区|分区|各区|地区|五区|不同区|borough|district", text, re.I)
        )
    )
    if area.parents:
        o.boroughs = list(area.parents)
    elif area.city or re.search(r"五(?:个)?(?:行政)?区|all (?:five |5 )?boroughs", text, re.I):
        o.boroughs = []
    if area.numbers and len(found := candidates(area)) == 1 and found[0].district:
        o.districts = [found[0].district]
    if codes := [c for c in AGENCIES if re.search(r"(?<![a-z])" + c + r"(?![a-z])", text, re.I)]:
        if (
            temporal.research()
            and "HPD" in codes
            and re.search(r"违规|violations?", text, re.I)
            and not re.search(
                r"agency HPD|HPD (?:requests?|complaints?)|HPD (?:请求|投诉)", text, re.I
            )
        ):
            codes.remove("HPD")
        o.agencies = codes or None
    ex = EXCLUDE.search(text)
    labels = list(LABEL.finditer(text))
    positive = [named_issue(m) for m in labels if not ex or m.start() < ex.start()]
    if positive and (
        re.search(r"只看|仅限|仅看|单独|只用|\bonly\b|\bjust\b|合并|combined?", text, re.I)
        or len(positive) == 1
        and not re.search(
            r"构成|结构|排第|排名|\bmix\b|rank|composition|比如|例如|such as|including|"
            r"周边问题|相关类别|所有相关|related (?:issues|categories)",
            text,
            re.I,
        )
    ):
        o.categories = issue_labels(list(dict.fromkeys(positive)), text)
    if re.search(r"所有类别|全部类别|all categories", text, re.I) and not positive:
        o.categories = []
    if not ex and not re.search(
        r"所有类别|全部类别|全部请求|所有请求|all (?:categories|requests)|例如|比如|such as",
        text,
        re.I,
    ):
        terms = set(positive)
        if re.search(
            r"(?<!非住宅)(?:供暖|暖气|供热)(?:及热水|和热水|/热水)?(?:投诉|请求|问题|报修)|"
            r"(?<!non-residential )\b(?:heat|heating)(?: and hot water)? "
            r"(?:complaints?|requests?|problems?)\b",
            text,
            re.I,
        ):
            terms.add("HEAT/HOT WATER")
            if (
                temporal.research()
                and len(terms) == 1
                and not re.search(
                    r"非住宅|non.residential|all heat|各类供暖|所有供暖|例如|比如|including",
                    text,
                    re.I,
                )
            ):
                o.categories = issue_labels(["HEAT/HOT WATER"], text)
        if len(terms) == 1:
            o.numerator = terms.pop()
    if RESET.search(text):
        o.exclude = []
    elif ex:
        excluded = [named_issue(m) for m in labels if m.start() >= ex.end()]
        if excluded:
            o.exclude = issue_labels(list(dict.fromkeys(excluded)), text)
        elif re.search(r"parking|停车", text[ex.end() :], re.I):
            o.exclude = list(PARKING)
            o.broad_exclusion = True
    # Scope extraction above still needs the entire request. A replaced or
    # explicitly excluded measure is not a second projection requirement.
    text = re.sub(
        r"(?:\b(?:rather than|instead of|not|don['’]t (?:show|use)|replace)\s+"
        r"(?:(?:the|a|monthly|raw)\s+)*(?:daily (?:average|mean)|closure rate|"
        r"closed percentage|counts?|totals?)\b|"
        r"(?:不要|不用|而非|不再|别)(?:显示|用|看)?(?:日均|结案率|关闭率|总数|总量))",
        "",
        text,
        flags=re.I,
    )
    for grain, rx in [
        ("week", r"每周|按周|逐周|weekly|each week"),
        ("month", r"按月|逐月|每月|月度|monthly|each month|month.by.month"),
        ("quarter", r"按季度|每季度|逐季|quarterly|each quarter"),
        ("day", r"(?<!平均)(?<!按)每天(?!平均)|逐日|按日(?!均)|daily trend|each day"),
    ]:
        if re.search(rx, text, re.I):
            o.grain = grain
            break
    if re.search(r"贡献|拆解|分解|contribut|decompos", text, re.I) and CHANGE.search(text):
        o.metric = "contribution"
        o.denominator = "net"
        if re.search(r"各区|行政区|borough|分区", text, re.I):
            o.component = "borough"
        elif re.search(r"类别|分类|categor", text, re.I):
            o.component = "category"
        elif re.search(r"机构|agenc", text, re.I):
            o.component = "agency"
        elif re.search(r"社区|district", text, re.I):
            o.component = "district"
    elif re.search(
        r"日均|平均每天|每天平均|按每天的?量|per (?:calendar )?day|"
        r"daily (?:mean|average)|average daily",
        text,
        re.I,
    ):
        o.metric = "daily"
    elif re.search(
        r"结案率|关闭率|(?:结案|关闭|closed).{0,16}(?:比例|占比|百分比)|"
        r"(?:占比|比例|百分比).{0,16}(?:结案|关闭|closed)|"
        r"\b(?:closure rate|closed (?:share|percentage|rate)|"
        r"(?:percent(?:age)?|share|fraction|proportion)\b[^.?!;]{0,55}\bclosed)\b|"
        r"(?<!\d)%\s*(?:of [^.?!;]{0,40})?\bclosed\b",
        text,
        re.I,
    ):
        o.metric = "closed_percent"
    elif re.search(r"百分点|percentage.points?", text, re.I):
        o.metric = "share_delta"
    elif re.search(r"占比|份额|比重|\bshares?\b", text, re.I):
        o.metric = "share"
    elif re.search(r"增长率|百分比变化|变化百分比|percentage change|percent change", text, re.I):
        o.metric = "change"
    elif re.search(
        r"(?:结案|关闭|办结|处理)(?:时长|耗时|时间中位数)|"
        r"(?:中位|median).{0,15}(?:结案|关闭|办结|clos|resolution)",
        text,
        re.I,
    ):
        o.metric = "hours"
    elif re.search(r"排名变化|名次变动|rank (?:movement|changes?)", text, re.I):
        o.metric = "rank_delta"
    elif re.search(r"排名|排第|\brank(?:ed|ing)?\b", text, re.I):
        o.metric = "rank"
    elif re.search(r"多少|总数|总量|how many|total requests|\bcounts?\b", text, re.I):
        o.metric = "count"
    if o.metric in {"share", "share_delta"} and (
        re.search(r"占.{0,10}(?:全部|所有|总)|of (?:all|total)|among all", text, re.I)
        or (
            o.categories
            and len({v.casefold() for v in o.categories}) == 1
            and o.boroughs
            and not re.search(r"全市|citywide|by borough|各区", text, re.I)
        )
    ):
        o.denominator = "all_categories"
    elif (
        not o.denominator
        and re.search(r"构成|结构|类别分布|\bmix\b|composition|breakdown of categor", text, re.I)
        and (o.boroughs or re.search(r"各区|borough", text, re.I))
    ):
        o.denominator = "local_mix"
    return o


def aligns(c: Comparison, q: Query) -> bool:
    if c.overlap:
        return False
    grain = next((d for d in q.group_by if d in TIME), None)
    if not grain:
        return False
    for span in (c.before, c.after):
        start = date.fromisoformat(span.start)
        end = date.fromisoformat(span.end_inclusive)
        if grain == "day":
            ok = start == end
        elif grain == "week":
            ok = start.weekday() == 0 and (end - start).days == 6
        else:
            size = 3 if grain == "quarter" else 1
            ok = (start.month - 1) % size == 0 and span == calendar_span(
                start.year, start.month, size
            )
        if not ok:
            return False
    return True


def aligned_pair(item: object, o: Objective | None, goals: list[str]) -> object:
    """Rank movement and net decomposition require aligned populations before top N.

    Complete a partial proposal before parsing (order/leaders require a baseline).
    The complete result still goes through Query validation and scope preflight.
    """
    if not isinstance(item, dict) or not o or not o.comparison or o.remeasure:
        return item
    if (
        temporal.research()
        and not item.get("group_by")
        and item.get("baseline") == o.comparison.before.model_dump()
        and item.get("start") == o.comparison.after.start
        and o.comparison.after.end_inclusive > temporal.source_windows()["311"]["complete_through"]
        and not any(item.get(k) for k in ("leaders", "order", "revise", "focus"))
    ):
        # A scalar cannot be decomposed. Retain just the requested observation;
        # the local coverage check must still mark it partial and disallow a rate.
        return {**item, "baseline": None, **o.comparison.after.model_dump()}
    implicit_dates = not any(item.get(k) for k in ("start", "end_inclusive", "closure"))
    if not (
        o.metric == "contribution"
        or {"drivers", "rank_change"}.intersection(goals)
        or (temporal.research() and o.comparison.kind == "yoy" and implicit_dates)
    ):
        return item
    dims = item.get("group_by") or ([o.component] if o.component else [])
    if (
        not isinstance(dims, list)
        or not dims
        or any(not isinstance(d, str) or d in TIME for d in dims)
        or item.get("focus")
        or item.get("revise")
    ):
        return item
    action = {**item, "group_by": dims}
    if not action.get("baseline"):
        action.update(baseline=o.comparison.before.model_dump(), **o.comparison.after.model_dump())
    if "rank_change" in goals and not action.get("leaders"):
        action["leaders"] = action.pop("top", None) or 10
    return action


def constrain(q: Query, o: Objective, *, drill: bool = False) -> tuple[Query, list[str]]:
    """Repair unambiguous mismatches before dispatch; revalidate the full materialized query."""
    proposal = q
    patch = {}
    if o.remeasure:
        # A challenged partition is part of the measurement, not a new model choice.
        # If there are several source reads, require an unambiguous match.
        candidates = o.remeasure
        for key in ("group_by", "start", "end_inclusive", *FACETS):
            matching = [p for p in candidates if getattr(p, key) == getattr(q, key)]
            if matching:
                candidates = matching
        if len(candidates) != 1:
            raise InvalidAction("Select one of the original remeasure scopes exactly.")
        source = candidates[0]
        if len(o.remeasure) > 1:
            return source, ["remeasure"] if source.key() != q.key() else []
        q = source
    for field in FACETS:
        if field == "districts" and len(o.places) == 1 and o.places[0].nearby and q.districts:
            if len(q.districts) != 1 or q.districts[0] not in o.places[0].nearby:
                raise InvalidAction(
                    "Use one verified neighboring district per query, or borough context."
                )
            continue
        expected = getattr(o, field)
        if expected is None:
            continue
        got = getattr(q, field)
        if set(got) == set(expected):
            continue
        if (
            field == "exclude"
            and o.broad_exclusion
            and set(expected) <= set(got) <= set(expected + ["Blocked Driveway"])
        ):
            continue
        if (
            field != "exclude"
            and got
            and (not expected or set(got) < set(expected))
            and (drill or (field == "boroughs" and field not in o.inherited and expected))
        ):
            continue
        patch[field] = expected
    if o.places and o.districts is None:
        # A district and a borough are two populations, not an AND of those filters.
        parents = q.boroughs or list({DISTRICTS[d][0] for d in q.districts})
        if len(parents) != 1 or parents[0] not in o.boroughs:
            raise InvalidAction("Use separate queries for each resolved area and comparison area.")
        local = [p for p in o.places if p.borough == parents[0]]
        codes = {p.district for p in local if p.district}
        sides = {d for p in local for d in p.nearby}
        if sides or len(codes) > 1:
            if q.districts and (len(q.districts) != 1 or q.districts[0] not in codes | sides):
                raise InvalidAction("Specify one verified district or side per query.")
            if not q.districts and not sides:
                raise InvalidAction("Specify one resolved district per query.")
        elif q.districts != list(codes):
            patch["districts"] = list(codes)
        patch["boroughs"] = parents
    if o.target_year and not in_target_year(q, o.target_year):
        raise InvalidAction("Specify both dates within the edited year, not the previous scope.")
    comp = o.comparison
    if comp and temporal.research() and not q.baseline:
        # A model may already have clipped an unfinished period to the last reported
        # observation. Keep the requested bounds so the result is marked partial.
        info = temporal.source_windows()["311"]
        for span in (comp.before, comp.after):
            if (
                q.start == span.start
                and q.end_inclusive in (info["last"], info["complete_through"])
                and q.end_inclusive < span.end_inclusive
            ):
                q = q.model_copy(update=span.model_dump())
                patch.update(span.model_dump())
                break
    if comp and q.baseline:
        if q.baseline != comp.before:
            patch["baseline"] = comp.before.model_dump()
        if window(q) != comp.after:
            patch.update(comp.after.model_dump())
    elif comp and not q.baseline:
        if window(q) not in (comp.before, comp.after):
            if not aligns(comp, q):
                raise InvalidAction(
                    "Use the specified windows separately or a pair, never a pooled total."
                )
            patch.update(join(comp.before, comp.after).model_dump())
    elif o.period and window(q) not in (o.period, o.complete_month):
        if not (drill and o.period.start <= q.start <= q.end_inclusive <= o.period.end_inclusive):
            patch.update(o.period.model_dump())
    if (
        q.baseline
        and q.baseline.end_inclusive >= q.start
        and q.end_inclusive >= q.baseline.start
        and not comp
    ):
        raise InvalidAction(
            "No overlap requested. Use distinct periods or clarify the subset comparison."
        )
    if (
        o.mode == "modify"
        and o.metric in {"closed_percent", "hours"}
        and not q.closure
        and not q.baseline
    ):
        patch["closure"] = True
    dims = q.group_by
    if o.grain and TIME.intersection(dims) and o.grain not in dims and not drill:
        patch["group_by"] = [o.grain if d in TIME else d for d in dims]
    if o.component and q.baseline and (not dims or dims[-1] != o.component):
        raise InvalidAction(
            "For contribution use the requested component as the last dimension; net is per prefix."
        )
    if (
        o.denominator == "local_mix"
        and "category" in dims
        and "borough" in dims
        and dims[-1] != "category"
    ):
        patch["group_by"] = [d for d in dims if d != "category"] + ["category"]
    if o.denominator == "all_categories" and patch.get("categories", q.categories):
        if not q.all_categories_base:
            patch["all_categories_base"] = True
        if dims[-1:] != ["category"]:
            patch["group_by"] = [d for d in patch.get("group_by", dims) if d != "category"] + [
                "category"
            ]
    if patch:
        q = Query.model_validate({**q.model_dump(), **patch})
    return q, sorted(k for k in Query.model_fields if getattr(q, k) != getattr(proposal, k))


def preserve_measure(q: Query, prior: list[Table]) -> Query:
    """A test of a local mix must condition on time, not divide by all months.

    A category filter alone removes that axis from the distribution. Restore
    it *after* time only if the analyst is testing this observed distribution.
    A separate temporal allocation question remains completely legitimate.
    """
    if not q.categories or not TIME.intersection(q.group_by) or q.all_categories_base:
        return q
    prefix = set(q.group_by) - TIME - {"category"}
    for t in reversed(prior):
        s = t.query
        if not s or s.group_by[-1:] != ["category"] or not s.group_by[:-1]:
            continue
        if set(s.group_by[:-1]) != prefix or s.categories and not s.all_categories_base:
            continue
        if not set(q.categories) <= {r.labels[-1] for r in t.rows}:
            continue
        if not all(set(getattr(q, k)) == set(getattr(s, k)) for k in FACETS if k != "categories"):
            raise InvalidAction("Retain the original cohort and exclusions for a persistence test.")
        dims = [d for d in q.group_by if d != "category"] + ["category"]
        return Query.model_validate(
            {**q.model_dump(), "group_by": dims, "all_categories_base": True}
        )
    return q


def in_target_year(q: Query, year: int) -> bool:
    return not q.baseline and q.start[:4] == q.end_inclusive[:4] == str(year)


def delivery_issue(o: Objective, tables: list[Table], refs: list[str]) -> str | None:
    """Check delivered tables, not the union of arbitrary endpoints in working memory."""
    qs = [t.query for t in tables if t.query]
    if not qs:
        return None
    if o.mode in {"cross", "discuss"}:
        return None
    if len(o.remeasure) > 1:
        return (
            None
            if {q.key() for q in o.remeasure} <= {q.key() for q in qs}
            else "Include each original measurement."
        )
    if o.persistence:
        axes = {
            t.query.group_by[-1]
            for t in tables
            if t.query
            and t.query.group_by
            and any(r.startswith(t.id + ".") and r.endswith(".share") for r in refs)
        }
        if "category" in axes and (axes & TIME or "borough" in axes):
            return "Compare the same share definition. Condition on period before the share axis."
    # Keep joint witnesses. A Queens table for January plus a Brooklyn table for
    # March cannot satisfy a Queens-in-March objective. Split area reads are fine.
    for k in FACETS:
        expected = getattr(o, k)
        if expected is None:
            continue
        qs = [
            q
            for q in qs
            if set(getattr(q, k)) == set(expected)
            or (k == "boroughs" and q.boroughs and set(q.boroughs) < set(expected))
            or (
                k == "districts"
                and not expected
                and len(o.places) == 1
                and len(q.districts) == 1
                and q.districts[0] in o.places[0].nearby
            )
            or (
                k == "exclude"
                and o.broad_exclusion
                and set(expected) <= set(q.exclude) <= set(expected + ["Blocked Driveway"])
            )
        ]
        if not qs:
            return "Use the required " + k + " and preserve unmodified filters."
    if o.target_year and any(not in_target_year(q, o.target_year) for q in qs):
        return "Use only the requested year, not the previous scope."
    if o.period:
        qs = [q for q in qs if window(q) in (o.period, o.complete_month)]
        if not qs:
            return "Use evidence for the requested period, not an older result."
    if o.comparison:
        c = o.comparison

        # Separate reads must cover *the same cohort* on both sides. A paired
        # table with the wrong baseline is not a standalone target observation.
        def covers(q: Query) -> bool:
            if q.baseline:
                return (
                    q.baseline == c.before
                    and window(q) == c.after
                    and (not o.component or q.group_by[-1:] == [o.component])
                )
            if o.metric == "contribution":
                return False
            if aligns(c, q) and window(q) == join(c.before, c.after):
                return True
            if window(q) not in (c.before, c.after):
                return False
            other = c.before if window(q) == c.after else c.after
            return any(
                not p.baseline
                and window(p) == other
                and all(set(getattr(p, k)) == set(getattr(q, k)) for k in FACETS)
                and p.all_categories_base == q.all_categories_base
                for p in qs
            )

        qs = [q for q in qs if covers(q)]
        if not qs:
            return "Show the requested baseline and target, in order, with the correct granularity."
    if any(p.district and not any(q.districts == [p.district] for q in qs) for p in o.places):
        return "Use the verified reported district for each landmark."
    if o.boroughs and {b for q in qs for b in q.boroughs} != set(o.boroughs):
        return "Cover every requested borough over the same dates and filters."
    if o.grain and not any(o.grain in q.group_by for q in qs):
        return "Deliver the requested calendar grain."
    if o.denominator == "local_mix" and not any(
        q.group_by[-1:] == ["category"] and ("borough" in q.group_by or len(q.boroughs) == 1)
        for q in qs
    ):
        return "Compare local composition: category last, within each borough."
    if o.denominator == "all_categories" and not any(
        q.group_by[-1:] == ["category"] and (not q.categories or q.all_categories_base) for q in qs
    ):
        return "Use all categories after exclusions as the share base."
    return None


def supported_side(o: Objective, tables: list[Table]) -> list[Table]:
    """Recover exact single-period evidence, never an unsupported comparison or rate."""
    if not temporal.research() or not o.comparison or o.remeasure:
        return []
    info = temporal.source_windows()["311"]
    spans = (o.comparison.before, o.comparison.after)
    if all(info["first"] <= p.start <= p.end_inclusive <= info["complete_through"] for p in spans):
        return []
    out = []
    for table in tables:
        q = table.query
        if (
            not q
            or q.baseline
            or table.total is None
            or window(q) not in spans
            or table.coverage == "unavailable"
        ):
            continue
        single = o.model_copy(update={"comparison": None, "period": window(q)})
        if not delivery_issue(single, [table], []):
            out.append(table)
    return out


def metric_issue(
    o: Objective, tables: list[Table], refs: list[str], derived: set[str]
) -> str | None:
    if o.metric in {"share_delta", "change", "closed_percent", "hours", "daily"} and (
        refs or tables and o.metric in {"closed_percent", "hours", "daily"}
    ):
        keys = {s.split(".")[-1] for s in refs} | derived
        if o.metric == "daily" and keys & {"weekend_daily", "weekday_daily"}:
            return None
        if o.metric == "daily" and any(t.contrast and t.contrast.metric == "daily" for t in tables):
            return None
        if o.metric not in keys and not any(
            t.contrast and t.contrast.metric == "share" and "delta" in keys
            for t in tables
            if o.metric == "share_delta"
        ):
            return "Cite the specifically requested measure: " + o.metric
    return None
