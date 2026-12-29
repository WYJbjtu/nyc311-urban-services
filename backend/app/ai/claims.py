"""Local checks on measured values. Not a judge of explanations or research designs."""

import re
from itertools import pairwise

from backend.app.ai.geography import extract
from backend.app.ai.meaning import LABEL, Comparison, calendar_terms, named_issue
from backend.app.ai.metrics import Metric
from backend.app.ai.semantic import TIME, InvalidAction, Table, lookup
from backend.app.schemas.geography import DISTRICTS

UP = re.compile(r"\b(?:rose|grew|increased|gained|climbed)\b|增加|增长|上升|升至|升到|提高", re.I)
DOWN = re.compile(
    r"\b(?:fell|declined|decreased|lost|dropped|diluted)\b|下降|减少|降至|降低|稀释|摊薄", re.I
)
HIGHER = re.compile(r"higher than|larger than|more than|above|高于|超过|大于", re.I)
LOWER = re.compile(r"lower than|smaller than|less than|below|低于|小于", re.I)
RANK = re.compile(
    r"\b(first|second|third|runner.up|immediately follows|highest|lowest|largest|smallest)\b"
    r"(?! (?:quarter|month|day|step|half|period))|第[一二三](?!季|周|天|个月)|最高|最低|居首",
    re.I,
)
POINTS = re.compile(r"\s*(?:个?百分点|percentage[ -]points?|pp\b)", re.I)


def labels(text: str) -> list[str]:
    return [named_issue(m) for m in LABEL.finditer(text)]


def subject(m: Metric, local: str) -> None:
    """Check explicit attribution, not an implied topic of the surrounding paragraph."""
    s = m.scope
    places = set(extract(local).parents)
    cats = set(labels(local)) - set(s.exclude)
    excluded = re.search(r"(?:exclud(?:ing|ed)|without|排除|去掉|剔除)\s*([^,，;；]+)", local, re.I)
    if excluded and labels(excluded[1]) and labels(excluded[1])[0] not in s.exclude:
        raise InvalidAction("Exclusion mismatch")
    if (
        m.name in {"net", "base", "before_base"}
        and places
        and places != set(s.facet("borough"))
        and not re.search(r"全市|citywide|denominator|分母", local, re.I)
    ):
        raise InvalidAction("Group scope mismatch")
    if m.name not in {"net", "base", "before_base"}:
        for axis, named in [("borough", places), ("category", cats)]:
            actual = set(s.facet(axis))
            if len(named) != 1:
                continue
            if axis == "borough" and (boards := s.facet("district")):
                # Grouped districts may have no explicit borough filter. Validate the
                # parent of the cited row rather than accepting any borough or none.
                parents = {
                    DISTRICTS[int(code)][0]
                    for code in boards
                    if str(code).isdecimal() and int(code) in DISTRICTS
                }
                if parents and named != parents:
                    raise InvalidAction("District and borough disagree")
                continue
            if not actual and re.search(
                r"全市|citywide|total across|out of|分母|denominator", local, re.I
            ):
                continue
            if axis == "category" and {v.casefold() for v in named} == {
                v.casefold() for v in actual
            }:
                continue
            if named != actual and not (
                named < actual and re.search(r"combined|together|合并|合计", local, re.I)
            ):
                raise InvalidAction("Subject mismatch")
        if len(s.facet("category")) == 1 and re.search(
            r"combined (?:heat|categor)|合并供暖|两类供暖", local, re.I
        ):
            raise InvalidAction("Single category, not combined")
    if m.kind == "share" and m.base:
        if (
            s.axes
            and s.axes[-1][0] in TIME
            and re.search(r"local (?:requests|share)|区内|占本区|占该区", local, re.I)
        ):
            raise InvalidAction("Time allocation, not local share")
        if m.base.facet("category") and re.search(
            r"of (?:all|total) (?:311 )?(?:requests|complaints)|(?:全部|所有)(?:311)?(?:请求|投诉)",
            local,
            re.I,
        ):
            raise InvalidAction("Filtered base, not all requests")
        if m.base.facet("borough") and re.search(
            r"of (?:the )?(?:citywide|NYC|city.s) (?:total|requests)|占全市", local, re.I
        ):
            raise InvalidAction("Local base, not citywide")
    try:
        terms = calendar_terms(local)
    except (ValueError, OverflowError):
        terms = []
    if (
        len(terms) == 1
        and not m.before
        and not re.search(r"比较|相比|相比于|compared|since|through|较|versus", local, re.I)
    ):
        p = terms[0][2]
        if (
            p.start > s.dates.end_inclusive
            or p.end_inclusive < s.dates.start
            or (s.dates.start < p.start and s.dates.end_inclusive == p.end_inclusive)
        ):
            raise InvalidAction("Period mismatch")
    if (
        not terms
        and not m.before
        and not re.search(
            r"比较|相比|compared|since|through|较|versus|同比|year.over.year|\byoy\b", local, re.I
        )
    ):
        mentioned = re.findall(r"(?<![\d$])20\d\d(?=\s*年|\b)", local)
        if (
            len(mentioned) == 1
            and not s.dates.start[:4] <= mentioned[0] <= s.dates.end_inclusive[:4]
        ):
            raise InvalidAction("Year mismatch")
    if m.name == "ratio" and m.before and len(terms) == 2:
        if {p.start for _, _, p, _ in terms} != {s.dates.start, m.before.dates.start}:
            raise InvalidAction("Ratio baseline mismatch")
    if (
        m.name == "net"
        and (places or cats)
        and re.search(r"净增|增量|gained|increase", local, re.I)
        and not re.search(r"全市|分母|citywide|denominator|overall", local, re.I)
    ):
        if places - set(s.facet("borough")) or cats - set(s.facet("category")):
            raise InvalidAction("Group net is not the component delta")


def direction(text: str, change: float) -> None:
    if not re.search(r"not|不是|而非|未必|并非", text, re.I) and (
        UP.search(text) and change <= 0 or DOWN.search(text) and change >= 0
    ):
        raise InvalidAction("Direction contradicts values")


def local_count_scope(before: str) -> None:
    """A regional count cannot supply an explicitly citywide value or denominator."""
    if re.search(
        r"(?:全市|全纽约市)(?:的|共计|合计|共有|总计|总量|总数|共|为|约|近|达|是|\s|[：:])*"
        r"$|\b(?:citywide|city.wide|NYC|city.s)(?: total| count| recorded| had| was| of|"
        r" is| approximately| about| roughly|[\s:])*$",
        before,
        re.I,
    ):
        raise InvalidAction("Use an unfiltered citywide count for this scope.")


def subperiod_scope(before: str) -> None:
    """A count in a time bucket cannot attest an explicit whole-window total."""
    phrase = re.split(r"[，,;；。]", before)[-1]
    if re.search(
        r"(?:(?:全期|全年|整个时段|观察期内|期间).{0,8}(?:总量|总数|共|总共)|累计|合计|共计|共记录|总计).{0,12}$|"
        r"\b(?:over the (?:entire|whole) (?:period|year)|period total|"
        r"full.year total|cumulative total|grand total)\b.{0,32}$",
        phrase,
        re.I,
    ) and not re.search(
        r"(?<!\d)\d{1,2}月|20\d\d-\d\d|本月|当月|该月|首月|单月|每月|"
        r"\b(?:month|week|day) of\b",
        phrase,
        re.I,
    ):
        raise InvalidAction(
            "A time bucket is not the whole period. Cite its date or the full base."
        )


def units(m: Metric, before: str, after: str) -> None:
    if m.name in {"count", "before_count", "base", "before_base"} and (
        m.scope.facet("borough") or m.scope.facet("district")
    ):
        local_count_scope(before)
    if m.name == "count" and any(axis in TIME for axis, _ in m.scope.axes):
        subperiod_scope(before)
    if (
        after.startswith(("%", "％"))
        and m.unit != "percent"
        or POINTS.match(after)
        and m.unit != "pp"
        or re.match(r"\s*(?:hours?\b|小时)", after, re.I)
        and m.unit != "hours"
    ):
        raise InvalidAction("Metric unit mismatch")
    if m.unit == "pp" and re.search(r"\bto\s*$|降至|升至|降到|升到", before, re.I):
        raise InvalidAction("Point change, not level")
    if m.name == "rank_delta" and re.search(r"第|排名|rank(?:ed)?\s*$", before, re.I):
        raise InvalidAction("Movement, not rank")
    if m.name in {"count", "base", "total"} and re.match(
        r"\s*(?:closed (?:requests|complaints)|已(?:结案|关闭))", after, re.I
    ):
        raise InvalidAction("All statuses, not Closed")
    for cue, fields in [
        (r"share|占比|份额", {"share", "before_share", "selected_share"}),
        (r"contribution|share of (?:the )?(?:gain|net change)|贡献率", {"contribution"}),
        (r"closure rate|结案率|关闭率", {"closed_percent"}),
    ]:
        if (
            re.search(rf"(?:{cue})\s*(?:was|is|of|为|是|[:：])?\s*$", before, re.I)
            and m.name not in fields
        ):
            raise InvalidAction("Wrong metric")
    if m.kind in {"point_change", "difference", "relative_change", "rank_movement"}:
        direction(re.split(r"[，,;；]", before)[-1][-24:], m.value)


def compare(
    sentence: str, matches: list[re.Match], facts: list[Metric], comparison: Comparison | None
) -> None:
    if re.search(r"分别|respectively", sentence, re.I):
        for axis, names in [("borough", extract(sentence).parents), ("category", labels(sentence))]:
            if len(names) == len(facts) and any(
                n not in m.scope.facet(axis) for n, m in zip(names, facts, strict=True)
            ):
                raise InvalidAction("Subject order mismatch")
    for i, (a, b) in enumerate(pairwise(facts)):
        gap = sentence[matches[i].end() : matches[i + 1].start()]
        if b.name in {"base", "before_base"} and re.search(r"/|out of|除以", gap, re.I):
            # A selected-category subtotal may use its own full-population base.
            subtotal = (
                a.name in {"total", "before_total"}
                and a.row == b.row.partition(".")[0]
                and bool(a.scope.categories)
                and not b.scope.categories
                and not b.scope.axes
            )
            if (a.row != b.row and not subtotal) or a.name.startswith(
                "before"
            ) != b.name.startswith("before"):
                raise InvalidAction("Denominator cohort mismatch")
        if (
            a.name in {"base", "before_base"}
            and b.kind == "share"
            and "=" in gap
            and (a.value != b.denominator or a.scope != b.base)
        ):
            raise InvalidAction("Denominator mismatch")
        if a.kind == b.kind and a.unit == b.unit:
            if (
                HIGHER.search(gap)
                and a.value <= b.value
                or LOWER.search(gap)
                and a.value >= b.value
            ):
                raise InvalidAction("Reversed ordering")
        if not re.search(r"\bto\b|→|至|到|变为", gap, re.I) or re.search("[,，]", gap):
            continue
        if a.kind in {"share", "rank"} and b.kind != a.kind:
            raise InvalidAction("Compare like measures")
        if a.kind != b.kind or a.unit != b.unit:
            continue
        if comparison and a.scope.dates == comparison.after and b.scope.dates == comparison.before:
            raise InvalidAction("Reversed periods")
        if (
            a.scope.facet("borough") != b.scope.facet("borough")
            and len(extract(sentence).parents) < 2
        ):
            raise InvalidAction("Changed borough")
        if (
            a.scope.facet("category") != b.scope.facet("category")
            and len(set(labels(sentence))) < 2
        ):
            raise InvalidAction("Changed category")
        if (
            a.base
            and b.base
            and a.base.cohort() != b.base.cohort()
            and re.search(r"same (?:base|denominator)|分母相同|同一分母", sentence, re.I)
        ):
            raise InvalidAction("Different bases")
        cue = sentence[matches[i - 1].end() if i else 0 : matches[i].start()]
        direction(
            re.split("[,，]", cue)[-1]
            + gap
            + (sentence[matches[i + 1].end() :] if len(facts) == 2 else ""),
            (b.value - a.value) * (-1 if a.kind == "rank" else 1),
        )


def local_shares(text: str, tables: list[Table]) -> None:
    """Check directions for unambiguous two-area share comparisons, even without slots."""
    panels = [
        t
        for t in tables
        if t.query
        and t.query.all_categories_base
        and t.query.group_by == ["category"]
        and not t.query.baseline
    ]
    if len(panels) != 2:
        return
    a, b = panels
    if any(
        getattr(a.query, k) != getattr(b.query, k)
        for k in ("start", "end_inclusive", "categories", "exclude", "agencies")
    ):
        return
    for clause in re.split(r"[，,；;]", text):
        names = labels(clause)
        areas = extract(clause).parents
        if len(names) != 1 or not areas or not re.search("占比|份额|share", clause, re.I):
            continue
        direction = re.search(r"更高|更低|高于|低于|higher|lower", clause, re.I)
        if not direction:
            continue
        shares = [next((r.share for r in t.rows if r.labels == names), None) for t in panels]
        if None in shares or len(set(a.query.boroughs + b.query.boroughs)) != 2:
            continue
        named = [i for i, t in enumerate(panels) if areas[0] in t.query.boroughs]
        if len(named) != 1:
            continue
        # If the only explicit area occurs after 'higher than', it is the comparator.
        left = named[0] if extract(clause[: direction.start()]).parents else 1 - named[0]
        higher = direction[0].lower() in {"更高", "高于", "higher"}
        if shares[left] == shares[1 - left] or (shares[left] > shares[1 - left]) != higher:
            raise InvalidAction("Reversed local shares")


def series_extreme(text: str, metric: str) -> str | None:
    if metric in {"delta", "change"}:
        unit = (
            r"(?:(?:month|week|year)[ -](?:over|on)[ -](?:month|week|year)|"
            r"monthly|weekly|daily|percentage|relative|absolute)"
        )
        prefix = rf"\b(?:biggest|largest|steepest|greatest|sharpest) (?:{unit} )*"
        low = re.search(prefix + r"(?:drop|decline|decrease|fall)\b|降幅最大|最大降幅", text, re.I)
        high = re.search(prefix + r"(?:gain|increase|rise|jump)\b|增幅最大|最大增幅", text, re.I)
    else:
        low = re.search(r"\b(?:lowest|smallest|fewest|shortest)\b|最低|最少|最短", text, re.I)
        high = re.search(r"\b(?:highest|largest|most|longest)\b|最高|最多|最长", text, re.I)
    if bool(low) == bool(high):
        return None
    return ("min_" if low else "max_") + metric


def ordering(text: str, facts: list[Metric], tables: list[Table]) -> None:
    """Catch clear contradictions, not every superlative or connective in an essay."""
    if (
        not tables
        or len(facts) > 1
        or re.search(r"\b(?:not|if|(?-i:may)|could|whether)\b|不是|并非|是否|假设|可能", text, re.I)
    ):
        return
    local_shares(text, tables)
    # A change is ranked by its own column, never by the current level.
    # Use the very same complete-series extrema exposed to the analyst.
    if len(facts) == 1 and facts[0].name in {"delta", "change", "daily", "closed_percent", "hours"}:
        m = facts[0]
        if "." in m.row and not re.search(r"second|third|第二|第三", text, re.I):
            table, _ = lookup(tables, m.row)
            extreme = series_extreme(text, m.name)
            if extreme and (leaders := table.extremes().get(extreme)):
                wrong_sign = m.name in {"delta", "change"} and (
                    m.value >= 0 if extreme.startswith("min_") else m.value <= 0
                )
                if wrong_sign or m.row not in leaders:
                    raise InvalidAction("Extreme mismatch")
                return
    cue = RANK.search(text)
    if facts:
        m = facts[0]
        if not cue or "." not in m.row:
            return
        t, r = lookup(tables, m.row)
        if not t.query:
            return
        key = m.name
    else:
        names, places = labels(text), extract(text).parents
        if not names and not places:
            return
        if not cue and not re.search(r"share|占比|份额", text, re.I):
            return
        if len(names) == 2 and re.search(r"(?:higher|lower) share than", text, re.I):
            for table in tables:
                values = [
                    r.share
                    for name in names
                    for r in table.rows
                    if name in r.labels and r.share is not None
                ]
                if len(values) == 2 and (values[0] > values[1]) != bool(
                    re.search("higher", text, re.I)
                ):
                    raise InvalidAction("Reversed shares")
        if len(names) > 1 and not re.search(r"immediately follows", text, re.I):
            return
        rows = [
            (t, r)
            for t in tables
            if t.query
            for r in t.rows
            if (not names or names[0] in r.labels)
            and (not places or set(places).intersection(r.labels + t.query.boroughs))
        ]
        if not cue:
            shifts = [r.share_delta for _, r in rows if r.share_delta is not None]
            if len(shifts) == 1:
                direction(re.split(r"\bbut\b|但", text, flags=re.I)[-1], shifts[0])
            return
        if len(rows) > 1 and len({r.rank for _, r in rows}) > 1:
            return
        if not rows:
            return
        t, r = rows[0]
        key = "count"
    n = (
        3
        if re.search("third|第三", cue[0], re.I)
        else 2
        if re.search("second|runner|follows|第二", cue[0], re.I)
        else 1
    )
    if re.search("(?:second )?largest (?:drop|decline|increase)", text, re.I):
        key = "delta"
    low = re.search("lowest|smallest|最低|largest (?:drop|decline)", text, re.I)
    rank = r.before_rank if key.startswith("before") else r.rank
    if re.search(r"still first|remained first|仍然是第一", text, re.I) and r.before_rank != 1:
        raise InvalidAction("Prior rank not established")
    if key in {"count", "share", "rank", "before", "before_rank", "before_share"} and not low:
        if rank and rank != n:
            raise InvalidAction("Rank mismatch")
    elif key in {"delta", "contribution", "count", "share"} and not t.truncated:
        v = getattr(r, key)
        peers = [
            getattr(p, key)
            for p in t.rows
            if p.labels[:-1] == r.labels[:-1] and getattr(p, key) is not None
        ]
        if v is not None and 1 + sum(x < v if low else x > v for x in peers) != n:
            raise InvalidAction("Extreme mismatch")
