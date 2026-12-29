"""Format verified values in prose only. Evidence and calculations remain unchanged."""

import math
import re
from collections.abc import Iterable
from decimal import Decimal

from backend.app.ai.geography import PublicArea, extract
from backend.app.ai.semantic import InvalidAction, Table
from backend.app.schemas.geography import DISTRICTS

# The decision can contain Markdown, full-width brackets and spaces, even after dots.
# Canonicalize *before* sentence splitting; do not infer a source, field or row.
_TOKEN = re.compile(
    r"(?<!`)`?[\[［【]\s*([AEWCHT])\s*(\d+)((?:\s*[.．]\s*[a-z0-9_]+)*)\s*[\]］】]`?"
    r"(?:[ \t]*([%％]))?",
    re.I,
)
UNRESOLVED = re.compile(
    r"[\[［【{]\s*`?\s*[AEWCHT]\s*\d|(?<![a-z0-9])[AEWCHT]\d+\s*\.\s*\w|"
    r"(?<![a-z0-9])[AEWCHT]\d+(?![a-z0-9])",
    re.I,
)


def display_requests(text: str) -> list[str]:
    """An explicit output preference, not a new measurement or a tool choice."""
    requested = []
    for match in re.finditer(
        r"(?P<text>仅文字|只要文字|text only)|"
        r"(?P<line>折线图?|趋势图|\bline (?:chart|graph|plot))|"
        r"(?P<bar>柱状图?|条形图?|\bbar (?:chart|graph|plot))|"
        # Leave 用 in the prefix so 不用表 and 不用表格 share the same negation.
        r"(?P<table>表格|(?<=图和)表|表(?=和图)|列表对比|(?:做|列|制|整理)成表|一张表|(?<=用)表|对比表|简表|\btables?\b)",
        text,
        re.I,
    ):
        if re.search(
            r"(?:(?:不(?:要|用|必|需要?|画|想|再)|别|无需|而非|而不是)\s*(?:再?用|画|展示|显示)?|"
            r"\b(?:not|no|without|instead of|rather than|don['’]t)\s+"
            r"(?:(?:use|show|include|draw|make|using|showing)\s+)?(?:(?:a|the|any)\s+)?)\s*$",
            text[: match.start()],
            re.I,
        ):
            continue
        if match.lastgroup == "text":
            return ["text"]
        if match.lastgroup and match.lastgroup not in requested:
            requested.append(match.lastgroup)
    return requested


def display_request(text: str) -> str | None:
    choices = display_requests(text)
    return choices[-1] if choices else None


def canonical_refs(text: str) -> str:
    def replace(m: re.Match[str]) -> str:
        source, index, tail, suffix = m.groups()
        field = re.sub(r"\s+", "", tail).replace("．", ".")
        return f"[{source.upper()}{index}{field}]" + ("%" if suffix else "")

    return _TOKEN.sub(replace, text)


def sentences(text: str) -> list[str]:
    # An abbreviated compass heading is part of a road name, not a sentence break.
    chunks = re.split(r"(?<=[。！？!?；;])|(?<=\.)(?<!\b[NESW]\.)(?=\s)|(?=\n)", text, flags=re.I)
    # An embedded semicolon is not a safe place to excise half a parenthetical.
    units = []
    depth = 0
    for chunk in chunks:
        if depth and units:
            units[-1] += chunk
        else:
            units.append(chunk)
        depth = max(
            0, depth + sum(chunk.count(c) for c in "(（") - sum(chunk.count(c) for c in ")）")
        )
    return units


def check_proxy_claim(text: str, places: list[PublicArea] | None) -> None:
    """Reject direct assertions that require finer geography or other measurements.

    A list of neighboring boards contains no orientation, distance gradient or
    building observations. Recommendations to check something are not claims.
    """
    if not places or not any(p.nearby for p in places):
        return
    if re.search(r"无法|不能|不代表|未必|\b(?:not|cannot|can't|doesn't|unknown)\b", text, re.I):
        return
    if not re.search(r"\[E\d|请求|投诉|占比|\b(?:requests?|complaints?|share)\b", text, re.I):
        return
    if re.search(
        r"[东西南北]{1,2}(?:面|侧|边)|(?<!Upper )(?<!Lower )\b(?:north|east|south|west)(?:ern)? "
        r"(?:side|edge)\b|"
        r"(?:说明|证明|显示).{0,12}(?:靠近?|越近|紧邻).{0,18}(?:更|较)|"
        r"\b(?:higher|lower|worse|louder|quieter) (?:closer|nearer) to\b",
        text,
        re.I,
    ):
        raise InvalidAction("Use verified neighboring names, not directions or proximity gradients")


def numeric_places(places: list[PublicArea] | None) -> re.Pattern[str]:
    """Protect verified labels only, never the same digits used as a measured value."""
    labels = []
    for place in places or []:
        for name in place.name.split(" & "):
            if not re.search(r"\d", name):
                continue
            label = re.escape(name)
            if place.kind in {"street", "intersection"}:
                label = re.sub(r"(?<=\d)(st|nd|rd|th)\b", r"(?:\1)?", label, flags=re.I)
                label = re.sub(
                    r"\b(West|East|North|South)\b", lambda m: rf"(?:{m[0]}|{m[0][0]}\.?)", label
                )
                label = label.replace("Street", "(?:Street|St)").replace("Avenue", "(?:Avenue|Ave)")
            labels.append(label)
    pattern = r"(?<![a-z0-9])(?:" + "|".join(labels) + r")(?![a-z0-9])" if labels else r"(?!)"
    return re.compile(pattern, re.I)


_DETAIL = re.compile(
    r"(?:精确|精准)(?!匹配|定位|对应|到|范围|地点)|精度|准确数|原始|完整数据|小数|"
    r"不要?四舍五入|保留.*位|详细|详解|"
    r"(?:计算|统计|分析)方法|公式|怎么算|如何计算|计算过程|研究(?!生)|统计分析|置信|误差|"
    r"相关系数|回归|显著性|"
    r"\b(?:(?:exact\w*|precis\w*)(?!\s+(?:location|street|place|geograph\w*|match|area))|"
    r"unrounded|raw|original data|decimal\w*|full data|detail\w*|"
    r"method\w*|formulas?|calculat\w*|research|statistical|confidence|margin of error|"
    r"correlation|regression|significance)\b",
    re.I,
)


def concise(question: str) -> bool:
    return bool(question and not _DETAIL.search(question))


def display_value(
    value: float,
    *,
    brief: bool,
    peers: Iterable[float] = (),
    percentage: bool = False,
    correlation: bool = False,
) -> str:
    """Don't collapse a real contrast into a tie, zero, 100%, or perfect correlation."""
    if value == int(value):
        return f"{int(value):,}"
    if not brief:
        return f"{Decimal(str(value)):,f}"
    magnitude = abs(value)
    resolution = min(magnitude, 0.1 if magnitude < 10 else 1.0)
    if percentage:
        resolution = min(resolution, abs(100 - magnitude))
    if correlation:
        resolution = min(resolution, 0.01, abs(1 - magnitude))
    for other in peers:
        if value != other:
            resolution = min(resolution, abs(other - value))
    digits = max(0, -math.floor(math.log10(resolution)))
    rendered = f"{value:,.{digits}f}"
    return rendered.rstrip("0").rstrip(".") if digits else rendered


_DISTRICT = re.compile(
    r"(?<![a-z])(?<!school )(?<!congressional )(?:community\s+district|district|CD)"
    r"\s*#?\s*(\d{1,3})(?!\d)|"
    r"第\s*([一二三四五六七八九十\d]{1,3})\s*(?:社区区?|报告区|上报区|辖区|区)|"
    r"(?:社区区|报告区|上报区|社区委员会辖区)\s*#?\s*(\d{1,3})(?!\d)|"
    r"(?<![\d.])(\d{3})\s*(?:社区区?|报告区|区)",
    re.I,
)


def district_codes(tables: list[Table]) -> set[int]:
    codes = {d for t in tables if t.query for d in t.query.districts}
    for table in tables:
        if table.query and "district" in table.query.group_by:
            i = table.query.group_by.index("district")
            codes.update(
                int(row.labels[i])
                for row in table.rows
                if len(row.labels) > i and row.labels[i].isdecimal()
            )
    return codes.intersection(DISTRICTS)


def correct_district(text: str, known: set[int], anchor: int | None) -> str:
    """Decode known codes; repair an ordinal only for a single verified place/area."""
    if not known or not (labels := list(_DISTRICT.finditer(text))):
        return text
    single = anchor in DISTRICTS and known == {anchor} and len(labels) == 1
    parents = set(extract(text).parents)

    def substitute(m: re.Match[str]) -> str:
        number = next(g for g in m.groups() if g)
        if number.isdecimal() and int(number) >= 100:
            code = int(number)
            if code not in known or code not in DISTRICTS:
                raise InvalidAction("Unsupported district code")
        elif (
            anchor is not None
            and single
            and not re.search(r"(?:不是|并非|而非|\bnot|instead of)\s*$", text[: m.start()], re.I)
        ):
            code = anchor
        else:
            return m[0]
        if len(parents) == 1 and DISTRICTS[code][0] not in parents:
            raise InvalidAction("District and borough disagree")
        return f"Community District {code % 100}" if m[1] else f"第{code % 100}社区区"

    return _DISTRICT.sub(substitute, text)
