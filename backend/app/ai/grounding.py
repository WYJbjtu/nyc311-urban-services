"""One pass over public prose: render slots and check local database facts against existing rows."""

import re
from dataclasses import dataclass, field
from datetime import date

from backend.app.ai.calculation import Result
from backend.app.ai.claims import POINTS, compare, direction, ordering, subject, units
from backend.app.ai.decisions import Decision, Goal, View
from backend.app.ai.geography import PublicArea, extract
from backend.app.ai.meaning import LABEL, Comparison, Objective, delivery_issue, objective
from backend.app.ai.metrics import Metric, resolve
from backend.app.ai.presentation import (
    UNRESOLVED,
    canonical_refs,
    check_proxy_claim,
    concise,
    correct_district,
    display_value,
    district_codes,
    numeric_places,
    sentences,
)
from backend.app.ai.semantic import TIME, InvalidAction, Table, next_bucket
from backend.app.schemas.geography import DISTRICTS

CELL = re.compile(r"\[(E\d{1,8})(?:\.(\d{1,3}))?\.([a-z_][a-z_0-9]*)\][%％]?")
SLOT = re.compile(r"\[(C[1-9]\d*)\]([%％]?)")
FIGURE = re.compile(r"(?<![a-zA-Z0-9.])[-+−]?\d+(?:,\d{3})*(?:\.\d+)?[%％]?")
CALENDAR = re.compile(
    r"(?<!\d)311(?!\d)|(?<!\d)20\d\d(?:[-–/]\d\d?(?:[-/]\d\d?)?)?"
    r"(?!\d|\s*(?:requests|reports|complaints|条|件|宗|%))|"
    r"(?<!\d)\d{1,2}(?:\s*[-–—至到~]\s*\d{1,2})?\s*[月日]|"
    r"(?:^|\n)\s*\d{1,2}[.)、](?!\d)\s*|\bQ[1-4]\b|\btop\s+\d{1,2}\b|前\s*\d{1,2}(?!\d)|"
    r"(?<!\d)\d{1,3}[- ]?(?:个月|months?\b|days?\b|天|个行政区|boroughs\b)|"
    r"(?:community )?(?:district|board|CD|CB)\s*#?\s*\d{1,3}|"
    r"\b(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+"
    r"(?:[12]?\d|3[01])(?:\s*(?:-|–|—|to|through)\s*(?:[12]?\d|3[01]))?(?!\d)",
    re.I,
)
UNBOUND = re.compile(
    r"\d|百分之|[一二三四五六七八九十百千万亿两]+(?:倍|万|千|百|成|件|宗|条|小时)|\b(?:million|thousand|hundred)\b",
    re.I,
)
EXAMPLE = re.compile(
    r"\b(?:suppose|assume|assuming|hypothetical|imagine|example|given|"
    r"your (?:numbers|figures|inputs)|if)\b|假设|假如|如果|举例|例如|按你|给定|你提供|题设",
    re.I,
)
OBSERVED = re.compile(
    r"\b(?:recorded|observed|logged|actual|database|NYC data|data (?:show|say))\b|"
    r"实际|实测|数据显示|数据库|记录了|查到",
    re.I,
)
REPORTS = re.compile(
    r"requests?|complaints?|reports?|cases|\bNYC\b|citywide|投诉|请求|报修|全市|纽约|\d\s*[件条宗]",
    re.I,
)


def brief_measurement(question: str) -> bool:
    """A request for raw (unnormalized) counts isn't a precision request."""
    return concise(
        re.sub(
            r"\braw (?=counts?|totals?|changes?|increases?|ranks?|volumes?)|"
            r"原始(?=数量|总量|增量|排名)",
            "",
            question,
            flags=re.I,
        )
    )


def number(key: str, value: float) -> str:
    suffix = (
        "%" if key in {"change", "share", "before_share", "closed_percent", "contribution"} else ""
    )
    return f"{value:,.3f}".rstrip("0").rstrip(".") + suffix


@dataclass
class Prose:
    text: str = ""
    references: list[str] = field(default_factory=list)
    rejected: int = 0
    issues: set[str] = field(default_factory=set)
    derived: set[str] = field(default_factory=set)


def measured(text: str, tables: list[Table], question: str) -> bool:
    if OBSERVED.search(text) and not re.match(r"\s*(?:suppose|if|assume|假设|如果)", text, re.I):
        return True
    if re.search(r"\bhad\b|共有|共收到|收到过", text, re.I) and not EXAMPLE.search(text):
        return True
    if EXAMPLE.search(text) or (not tables and EXAMPLE.search(question)):
        return False
    if re.fullmatch(r"[\d.,% ×÷=*/+\-−()]+", text) and re.search(r"[×÷=*/+]", text):
        return False
    return bool(
        tables
        or REPORTS.search(text)
        or extract(text).parents
        or LABEL.search(text)
        or REPORTS.search(question)
        and re.search(r"total|share|count|总量|合计|占比", text, re.I)
    )


def district_label(text: str, start: int, end: int, known: set[int]) -> bool:
    """A verified geography identifier isn't a count. Do not whitelist arbitrary digits."""
    if not text[start:end].isdecimal():
        return False
    n = int(text[start:end])
    return (n in known or n in {d % 100 for d in known}) and bool(
        re.search(
            r"(?:报告区|社区(?:委员会)?(?:辖区|区)?|辖区|区号|地区|编号)\s*[:：#]?\s*$",
            text[:start],
        )
        or re.match(r"\s*(?:号?(?:社区|报告|辖)?区|社区委员会|社区板)", text[end:])
        or n in known
        and re.search(r"(?:\(|（|代码|区)\s*$", text[:start])
    )


def check_district(text: str, codes: set[int]) -> None:
    """A district ordinal is local to its borough, not the whole city."""
    if not codes:
        return
    for clause in re.split(r"[，,；;。]|\band\b|和|与", text, flags=re.I):
        district = re.search(
            r"(?<!school )(?<!congressional )\b(?:community district|district|CD|CB)\s*#?\s*"
            r"(\d{1,3})(?!\d)|第\s*(\d{1,3})\s*(?:社区区?|报告区|辖区|区)",
            clause,
            re.I,
        )
        if not district:
            continue
        n = int(district[1] or district[2])
        areas = extract(clause).parents
        if not any(
            code in DISTRICTS
            and n in {code, code % 100}
            and (len(areas) != 1 or DISTRICTS[code][0] in areas)
            for code in codes
        ):
            raise InvalidAction("District and cited area disagree")


def without_labels(text: str, ids: set[str]) -> str:
    """Remove standalone source citations, never cell references or unknown IDs."""

    def label(m: re.Match[str]) -> str:
        return "" if set(re.findall(r"[EAWHTR]\d+", m[0])) <= ids else m[0]

    group = r"\s*[EAWHTR]\d+(?:\s*[,，、]\s*[EAWHTR]\d+)*\s*"
    return re.sub(rf"[ \t]*(?:\[{group}\]|\({group}\)|（{group}）)", label, text)


def literals(
    text: str,
    tables: list[Table],
    calculations: list[Result],
    districts: set[int],
    names: re.Pattern[str],
) -> str:
    """Match literal measured values without searching a different cohort or running SQL."""
    protected = [m.span() for rx in (CELL, SLOT, CALENDAR, names) for m in rx.finditer(text)]
    prior_row = None

    def replace(m: re.Match) -> str:
        nonlocal prior_row
        if any(a <= m.start() < b for a, b in protected) or district_label(
            text, m.start(), m.end(), districts
        ):
            return m[0]
        before, after = text[: m.start()], text[m.end() :]
        raw = m[0].replace(",", "").replace("−", "-")
        pct = raw.endswith(("%", "％"))
        value = float(raw.rstrip("%％"))
        if value == 100 and re.search(r"[×*]\s*$", before):
            return m[0]
        if pct:
            for t in tables:
                if t.selected_share == value:
                    return f"[{t.id}.selected_share]"
            keys = ("share", "before_share", "change", "closed_percent", "contribution")
        elif POINTS.match(after):
            keys = ("share_delta",)
        elif re.search(r"rank(?:ed)?\s*#?\s*$|第\s*$", before, re.I) or re.match(
            r"(?:st|nd|rd|th)\b", after
        ):
            keys = (
                ("before_rank", "rank")
                if re.search(r"from rank\s*$|从第\s*$", before, re.I)
                else ("rank", "before_rank")
            )
        elif re.match(r"\s*(?:hours?|小时)", after, re.I):
            keys = ("hours", "p25", "p75")
        else:
            keys = (
                "count",
                "before",
                "after",
                "delta",
                "base",
                "before_base",
                "net",
                "daily",
                "closed",
                "eligible",
            )
        # Preserve exact observed precision, preferring levels over identical bases.
        for key in keys:
            possible = []
            for t in tables:
                for i, row in enumerate(t.rows, 1):
                    if getattr(row, key) == value:
                        possible.append(f"{t.id}.{i}.{key}")
            if possible:
                local = re.split(r"[,，;；]", before)[-1]
                if len(possible) > 1 or key in {"rank", "before_rank"}:
                    possible = [ref for ref in possible if compatible(tables, ref, local)]
                if possible:
                    if key == "rank" and prior_row and f"{prior_row}.rank" in possible:
                        return f"[{prior_row}.rank]"
                    prior_row = possible[0].rsplit(".", 1)[0] if key == "before_rank" else None
                    return f"[{possible[0]}]"
        if not pct:
            for t in tables:
                for key in ("total", "before_total", "net"):
                    if getattr(t, key) == value:
                        return f"[{t.id}.{key}]"
        for c in calculations:
            if c.refs and c.value == value and pct == c.display.endswith("%"):
                return f"[{c.id}]"
        raise InvalidAction("No matching database value")

    return FIGURE.sub(replace, text)


def compatible(tables: list[Table], ref: str, local: str) -> bool:
    try:
        subject(resolve(tables, ref), local)
        return True
    except InvalidAction:
        return False


def render(
    sentence: str,
    tables: list[Table],
    comparison: Comparison | None,
    calculations: list[Result],
    question: str,
    prior: list[Metric],
    discussion: bool,
    districts: set[int],
    peers: dict[tuple[str, tuple], set[float]],
    names: re.Pattern[str],
) -> tuple[str, list[Metric], set[str]]:
    derived = set()
    if re.search(r"\]\[|\d\[E|\]\d|https?://|<[^>]+>|```|\bsk-", sentence, re.I):
        raise InvalidAction("Invalid display")
    # Remove stray source labels, not the finding beside them.
    sentence = re.sub(
        r"(?<!\[)\b(E\d+)\b(?!\.)\s*",
        lambda m: "" if any(t.id == m[1] for t in tables) else m[0],
        sentence,
    )
    plain = names.sub(" ", SLOT.sub("", CELL.sub("", sentence)))
    check_district(plain, districts)
    if UNRESOLVED.search(plain) or re.search(r"[\[［【{]\s*[RP]\d", plain, re.I):
        raise InvalidAction("Unknown reference")
    database = measured(plain, tables, question)
    if database and UNBOUND.search(CALENDAR.sub("", plain)):
        sentence = literals(sentence, tables, calculations, districts, names)
        if re.search(
            r"[一二三四五六七八九十百千万亿两]+(?:倍|万条|千条|百条)|"
            r"\b(?:million|thousand|hundred) (?:requests|reports|complaints)",
            plain,
            re.I,
        ):
            raise InvalidAction("Unsupported magnitude")
    if tables:
        spans = [d for t in tables if t.query for d in (t.query, t.query.baseline) if d]
        full_years = (
            bool(spans)
            and all(t.coverage == "complete" for t in tables)
            and all(
                d.start.endswith("-01-01") and d.end_inclusive == d.start[:4] + "-12-31"
                for d in spans
            )
        )
        if not full_years:
            sentence = re.sub(r"全年(?=最低|最高|第|总量|峰值|共|占比|\s*\[)", "观察期内", sentence)
            sentence = re.sub(
                r"(swing|increase|decline|peak|low|high|month) of the year\b",
                r"\1 of the observation window",
                sentence,
                flags=re.I,
            )
            if re.search(
                r"(?:is a|for the) full year|这是全年|20\d\d年?全年", plain, re.I
            ) and not re.search(r"not|并非|不是|无法|未满|非全年", plain, re.I):
                raise InvalidAction("Not a complete calendar year")
        if any(t.truncated for t in tables) and re.search(
            r"经\s*top\s*截断后|分母(?:是|为|只含)(?:展示的)?前|"
            r"(?:denominator|base) (?:is|includes) (?:only )?the top|"
            r"unique to|exclusive to|仅存在|特有",
            plain,
            re.I,
        ):
            raise InvalidAction("Top cut is not a population")
        if not re.search(
            r"not(?! just)|不能|并非|不是|无法|未必|可能|could|may|might", plain, re.I
        ) and re.search(
            r"(?:cold(?:er)? weather|temperature) (?:drove|caused)|"
            r"随气温下降|已排除人口|极强的季节性|311.{0,8}记录的是.{0,5}打了电话|"
            r"(?:说明|证明|反映出?).{0,5}(?:居住密度|人口密度|老旧住房|房龄)|"
            r"statistically significant|are independent samples|"
            r"share gap .*wider than the volume gap|占比差距比数量差距更大",
            plain,
            re.I,
        ):
            raise InvalidAction("Unmeasured data or coverage")
    matches = list(CELL.finditer(sentence))
    facts = [resolve(tables, m[0].strip("%％[]")) for m in matches]
    for i, (match, fact) in enumerate(zip(matches, facts, strict=True)):
        left = sentence[matches[i - 1].end() if i else 0 : match.start()]
        right = sentence[match.end() : matches[i + 1].start() if i + 1 < len(matches) else None]
        units(fact, left, match[0].partition("]")[2] + right)
        # Attach postpositive qualifiers to their own value, not to the next one:
        # “x in April, y in May” and “x of Queens requests vs y of Brooklyn requests”.
        suffix = r"^\s*(?:requests |complaints )?(?:in|during|on|of)\s+"
        boundary = r"\b(?:to|versus|and|vs|while)\b|[,;]"
        local = left
        if i and re.match(suffix, left, re.I):
            local = re.split(boundary, left, maxsplit=1, flags=re.I)[-1]
        if len(matches) == 1:
            local += right
        elif re.match(suffix, right, re.I):
            local += re.split(boundary, right, flags=re.I)[0]
        if (
            fact.name == "net"
            and "." in fact.row
            and i
            and facts[i - 1].row == fact.row
            and re.search(r"净增|增量|gained", left, re.I)
            and not re.search("全市|分母|citywide", left, re.I)
        ):
            raise InvalidAction("Use the component delta, not the group net")
        if (
            fact.name == "total"
            and fact.scope.categories
            and re.search(
                r"(?:全部|所有|总|分母)(?:311)?(?:投诉|请求)?(?:数|量)?(?:共|为|是|有)?[：:\s]*$|"
                r"(?:out of|denominator(?: is| of)?)\s*$",
                left,
                re.I,
            )
        ):
            raise InvalidAction("Selected total used as denominator")
        subject(fact, local)
        boards = {int(d) for d in fact.scope.facet("district") if str(d).isdecimal()}
        if boards:
            check_district(local, boards)
    compare(sentence, matches, facts, comparison)
    # A step in a proposed study isn't a rank assertion about the last table.
    if database and (facts or not discussion):
        ordering(plain, facts, tables)
    if not facts and len(prior) == 2:
        if all(m.kind == "share" for m in prior) and re.search("was diluted|被稀释", plain, re.I):
            direction(plain, prior[1].value - prior[0].value)
        if (
            all(m.kind == "contribution" for m in prior)
            and re.search("合计.*超过.*净|together.*exceed.*net", plain, re.I)
            and sum(m.value for m in prior) <= 100
        ):
            raise InvalidAction("Components do not exceed net")
    brief = brief_measurement(question)
    values = iter(
        display_value(
            m.value,
            brief=brief and m.unit != "hours",  # preserve quarter-hour differences
            peers=peers.get((m.unit, m.scope.facet("category")), ()),
            percentage=m.unit == "percent",
        )
        + ("%" if m.unit == "percent" else "")
        for m in facts
    )

    def cell_text(match: re.Match[str]) -> str:
        printed = next(values)
        if (
            match[3] in {"rank", "before_rank"}
            and re.search(r"\bthe\s+$", sentence[: match.start()], re.I)
            and re.match(
                r"\s+(?:most|least|largest|smallest|highest|lowest)\b",
                sentence[match.end() :],
                re.I,
            )
        ):
            n = int(printed.replace(",", ""))
            printed += (
                "th" if 11 <= n % 100 <= 13 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
            )
        return printed

    rendered = CELL.sub(cell_text, sentence)

    def result(match: re.Match) -> str:
        c = next((r for r in calculations if r.id == match[1]), None)
        if not c:
            raise InvalidAction("Unknown calculation")
        inputs = [resolve(tables, ref) for ref in c.refs]
        if match[2] and c.op not in {"percent", "change"} and inputs:
            raise InvalidAction("Wrong unit for a derived value")
        if POINTS.match(sentence[match.end() :]) and (
            c.op in {"percent", "change"}
            or inputs
            and not (c.op == "subtract" and all(m.unit == "percent" for m in inputs))
        ):
            raise InvalidAction("Only a difference of percentages is a percentage-point change.")
        if c.op == "change" or c.metric == "share_delta":
            direction(re.split(r"[,，;；]", sentence[: match.start()])[-1][-24:], c.value)
        if database and len(inputs) != len(c.args):
            raise InvalidAction("Illustrative calculation is not an observation")
        if inputs:
            local = re.split(r"[,，;；]", sentence[: match.start()])[-1]
            if len(matches) == 0 and len(SLOT.findall(sentence)) == 1:
                local = plain
            if all(m.scope == inputs[0].scope for m in inputs) or c.op == "percent":
                subject(inputs[0], local)
            else:
                places = {p for m in inputs for p in m.scope.facet("borough")}
                if set(extract(local).parents) - places:
                    raise InvalidAction("Calculation belongs to a different area")
            derived.add(c.metric)
        facts.extend(inputs)
        percentage = c.op in {"percent", "change"}
        printed = display_value(
            c.value,
            brief=brief and bool(inputs),
            peers=(r.value for r in calculations if r.op == c.op),
            percentage=percentage,
        )
        return printed + ("%" if percentage else match[2])

    rendered = SLOT.sub(result, rendered)
    if facts:
        rendered = re.sub(
            r"\b(?:fell|declined|dropped|decreased) by (?=-\d)", "changed by ", rendered, flags=re.I
        )
        rendered = re.sub(r"(?:下降|减少|下跌)了?\s*(?=-\d)", "变化为 ", rendered)
    return rendered, facts, derived


def cited_values(text: str, tables: list[Table]) -> dict[tuple[str, tuple], set[float]]:
    """Only use values shown together to choose precision, not unrelated rows."""
    peers: dict[tuple[str, tuple], set[float]] = {}
    for m in CELL.finditer(text):
        try:
            fact = resolve(tables, m[0].strip("%％[]"))
        except InvalidAction:
            continue  # Normal binding will reject the offending sentence.
        peers.setdefault((fact.unit, fact.scope.facet("category")), set()).add(fact.value)
    return peers


def bind(
    text: str,
    tables: list[Table],
    comparison: Comparison | None = None,
    *,
    calculations: list[Result] | None = None,
    question: str = "",
    discussion: bool = False,
    places: list[PublicArea] | None = None,
    peers: dict[tuple[str, tuple], set[float]] | None = None,
) -> Prose:
    result = Prose()
    parts = []
    prior = []
    text = without_labels(canonical_refs(text), {t.id for t in tables})
    if peers is None:
        peers = cited_values(text, tables) if brief_measurement(question) else {}
    names = numeric_places(places)
    districts = district_codes(tables)
    district = places[0].district if places and len(places) == 1 else None
    if district:
        districts.add(district)
    for sentence in sentences(text):
        try:
            check_proxy_claim(sentence, places)
            rendered, prior, derived = render(
                correct_district(sentence, districts, district),
                tables,
                comparison,
                calculations or [],
                question,
                prior,
                discussion,
                districts,
                peers,
                names,
            )
            parts.append(rendered)
            result.references.extend(m.ref for m in prior)
            result.derived.update(derived)
        except InvalidAction as exc:
            prior = []
            result.rejected += 1
            result.issues.add(str(exc) or "Unsupported database value")
    result.text = re.sub(r"\n{3,}", "\n\n", "".join(parts).strip())
    result.text = re.sub(r"；(?=\s*(?:\n|$))", "。", result.text)
    # A valid mixed-source fragment may still have a following clause.
    if result.rejected:
        result.text = re.sub(r";(?=\s*(?:\n|$))", ".", result.text)
    return result


def evidence_goals(tables: list[Table]) -> set[Goal]:
    got: set[Goal] = {"discussion", "explanation", "coverage"}
    if len({t.query.key() for t in tables if t.query and t.total is not None}) > 1:
        got.add("comparison")
    for t in tables:
        q = t.query
        if t.contrast:
            got.add("comparison")
        if not q or t.total is None:
            continue
        got.add("volume")
        if q.baseline:
            got.update(["comparison", "time"])
            if t.rows:
                got.add("drivers")
            if any(r.rank_delta is not None for r in t.rows):
                got.add("rank_change")
        if q.closure:
            got.add("closure")
        if q.exclude:
            got.add("exclusion")
        if q.group_by and t.rows:
            got.update(["ranking", "share"])
            if len(t.rows) > 1:
                got.add("comparison")
            if TIME.intersection(q.group_by) or "weekday" in q.group_by:
                got.add("time")
            if "category" in q.group_by:
                got.add("mix")
            if {"borough", "district"}.intersection(q.group_by):
                got.add("geography")
    if (
        len(
            {
                t.query.boroughs[0]
                for t in tables
                if t.query and t.total is not None and len(t.query.boroughs) == 1
            }
        )
        > 1
    ):
        got.add("geography")
    return got


def obligations(text: str) -> set[Goal]:
    if EXAMPLE.search(text) and not OBSERVED.search(text):
        return set()
    patterns = {
        "time": (
            r"seasonal (?:pattern|trend)|month.by.month|monthly trend|each week|weekly|"
            r"over time|weekday pattern|季节性|逐月|每月趋势|每周|时间变化|月度走势"
        ),
        "mix": (
            r"which categories led|most common (?:problem|complaint|categor)|"
            r"主要类别|category mix|problem mix|问题结构|主要城市问题"
        ),
        "geography": r"across boroughs|by borough|各区|不同地区|哪些地区|分区对比",
        "closure": (
            r"closure (?:rate|time|typically)|median (?:time to )?clos|"
            r"结案率|关闭时长|结案时长"
        ),
        "rank_change": (
            r"rank(?:ing)? (?:shift|change|movement)s?|moved in rank|both ranks|"
            r"(?:lost|gained|changed) rank|"
            r"名次变化|排名变化|排名变动"
        ),
        "drivers": (
            r"contribut(?:ed|ion|ions) (?:most |to ).*(?:rise|fall|drop|increase|"
            r"decrease|change)|(?:增量|降幅|变化|增长|增幅).*贡献|"
            r"贡献.*(?:增量|降幅|变化)|(?:拆解|分解).*净变化"
        ),
        "discovery": (
            r"(?:发现|寻找|找出|挖掘).*(?:现象|线索|异常)|"
            r"discover (?:a|any) pattern|open.ended investigation"
        ),
        "volume": r"how many (?:311 )?(?:requests|complaints|reports)|多少(?:条|件)?(?:投诉|请求)",
    }
    goals = {goal for goal, rx in patterns.items() if re.search(rx, text, re.I)}
    if re.search(
        r"是否必须|不必|能.{0,8}证明|研究设计|可证伪|independent samples|"
        r"(?:must|need not) .* (?:rise|similar|equal|the same)",
        text,
        re.I,
    ):
        goals.difference_update({"geography", "time"})
    return goals


def check_scope(
    message: str, tables: list[Table], requirement: Objective | None = None
) -> str | None:
    return delivery_issue(requirement or objective(message), tables, [])


def _time_axis(t: Table, grain: str) -> bool:
    if t.truncated or not t.query or not t.rows[0].labels:
        return False
    try:
        first = date.fromisoformat(t.rows[0].labels[0])
        if (
            (grain == "week" and first.weekday() != 0)
            or (grain in {"month", "quarter"} and first.day != 1)
            or (grain == "quarter" and first.month not in {1, 4, 7, 10})
        ):
            return False
        label = first.isoformat()
        for i, row in enumerate(t.rows):
            if row.labels != [label] or label > t.query.end_inclusive or (i and row.delta is None):
                return False
            # The first bucket can start before the selected window, but must overlap it.
            label = next_bucket(label, grain).isoformat()
            if label <= t.query.start:
                return False
    except (ValueError, OverflowError):
        return False
    return True


def views(decision: Decision, tables: list[Table]) -> list[View]:
    accepted = []
    for v in decision.views:
        t = next((t for t in tables if t.id == v.source), None)
        if (
            not t
            or not t.query
            or len(t.rows) < 2
            or not all(getattr(r, v.metric) is not None for r in t.rows)
        ):
            continue
        dims = t.query.group_by
        if v.kind != "table":
            if t.coverage != "complete" or v.metric in {"delta", "share_delta", "contribution"}:
                continue
            if v.kind in {"composition", "grouped"}:
                if len(dims) != 2 or not 2 <= len({r.labels[0] for r in t.rows}) <= 12:
                    continue
                if v.kind == "composition" and (v.metric != "share" or dims[-1] in TIME):
                    continue
                if v.kind == "grouped" and len({r.labels[-1] for r in t.rows}) > 8:
                    continue
            elif len(dims) != 1:
                continue
            elif dims[0] in TIME:
                if not _time_axis(t, dims[0]):
                    continue
            elif v.kind != "bar":
                continue
        if v not in accepted:
            accepted.append(v)
    return accepted


def scope(t: Table, zh: bool) -> str:
    q = t.query
    if not q:
        return ""
    items = [
        f"{q.start} – {q.end_inclusive}",
        ", ".join(q.boroughs) or ("纽约全市" if zh else "NYC"),
    ]
    if q.baseline:
        items.insert(0, f"{q.baseline.start} – {q.baseline.end_inclusive} →")
    if q.districts:
        items.append(
            ("上报辖区 " if zh else "Community District ")
            + ", ".join(f"{d % 100} ({d})" for d in q.districts)
        )
    if q.categories:
        items.append(" + ".join(q.categories))
    if q.exclude:
        items.append(("排除 " if zh else "Excluding ") + ", ".join(q.exclude))
    if q.agencies:
        items.append(", ".join(q.agencies))
    if "district" in q.group_by:
        items.append("仅常规社区区" if zh else "Regular boards only")
    if t.coverage == "partial":
        items.append("仅部分观测" if zh else "Partial observations only")
    if t.coverage == "unavailable":
        items.append("无覆盖" if zh else "No coverage")
    return " · ".join(items)


def fallback(tables: list[Table], zh: bool) -> str:
    lines = [
        "未能完成解读。以下为已核实的部分结果："
        if zh
        else "Interpretation incomplete. Here is what I could verify:"
    ]
    for t in tables:
        if not t.query:
            continue
        lines.append(scope(t, zh))
        if t.total is None:
            continue
        if t.before_total is not None:
            lines.append(
                f"{t.before_total:,} → {t.total:,} · "
                + ("净变化 " if zh else "Net ")
                + f"{t.net:+,}"
            )
        else:
            lines.append(f"{t.total:,} 条请求。" if zh else f"{t.total:,} requests.")
        selection = t.rows[:5]
        if (
            len(t.query.group_by) == 2
            and t.query.group_by[0] in TIME
            and t.rows
            and not t.truncated
            and t.coverage == "complete"
        ):
            name = t.rows[0].labels[1]
            series = [r for r in t.rows if r.labels[1] == name and r.share is not None]
            if len(series) == len({r.labels[0] for r in t.rows}) > 1:
                first, last = min(series, key=lambda r: r.share), max(series, key=lambda r: r.share)
                lines.append(
                    f"• {name} · "
                    + ("各期占比范围 " if zh else "Within-period share range ")
                    + f"{first.share}% ({first.labels[0]}) – {last.share}% ({last.labels[0]}) · "
                    + ("排名第一的时段 " if zh else "Periods ranked first ")
                    + f"{sum(r.rank == 1 for r in series)}/{len(series)}"
                )
                continue
        if len(t.query.group_by) > 1:
            prefixes = list(dict.fromkeys(tuple(r.labels[:-1]) for r in t.rows))
            selection = [
                r
                for prefix in prefixes[:6]
                for r in [r for r in t.rows if tuple(r.labels[:-1]) == prefix][:2]
            ]
        for r in selection:
            if not r.labels:
                continue
            line = f"• {' / '.join(r.labels)}: {r.count:,}"
            if r.before is not None:
                line = f"• {' / '.join(r.labels)}: {r.before:,.0f} → {r.count:,} ({r.delta:+,.0f})"
                if r.contribution is not None:
                    line += (" · 贡献 " if zh else " · Of net change ") + f"{r.contribution}%"
                if r.before_rank and r.rank:
                    line += (" · 排名 " if zh else " · Rank ") + f"{r.before_rank} → {r.rank}"
                if r.share_delta is not None:
                    line += (" · 份额变化 " if zh else " · Share shift ") + f"{r.share_delta:+} pp"
            elif r.share is not None:
                line += f" ({number('share', r.share)} · {r.count:,}/{r.base:,})"
            lines.append(line)
    return "\n".join(lines)
