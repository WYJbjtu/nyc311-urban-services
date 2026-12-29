"""Bind explicit user constraints *after* the planner selects a timetable operation.

Do not infer a home borough from a destination. Only a single unambiguous quantity
with the right unit and role can override a default. Never use a market result here.
"""

import re
from decimal import Decimal

from backend.app.ai.area_comparison import Criteria
from backend.app.ai.contracts import Dates
from backend.app.ai.geography import extract
from backend.app.ai.meaning import Comparison, calendar_span, dates
from backend.app.ai.semantic import InvalidAction
from backend.app.ai.transit_tools import Transit

_WORDS = {
    "zero": 0,
    "no": 0,
    "零": 0,
    "one": 1,
    "一": 1,
    "two": 2,
    "两": 2,
    "二": 2,
    "three": 3,
    "三": 3,
    "four": 4,
    "四": 4,
    "five": 5,
    "五": 5,
}
_N = "(?:" + "|".join(_WORDS) + r"|\d{1,2})"


def _one(values: list[str]) -> int | None:
    numbers = {int(v) if v.isdigit() else _WORDS[v] for v in values}
    return next(iter(numbers)) if len(numbers) == 1 else None


def roommates(text: str) -> int | None:
    return _one(
        re.findall(
            rf"(?<![a-z0-9])({_N})\s*(?:名|个|位)?\s*(?:室友|room[ -]?mates?\b)", text.casefold()
        )
    )


def _minutes(text: str) -> int | None:
    terms = []
    for match in re.finditer(r"(?<![\d.])(\d{1,3})[ -]*(?:min(?:utes?)?s?\b|分钟)", text):
        before, after = text[: match.start()], text[match.end() :]
        if re.search(
            r"(?:walk\w*|wait\w*|步行|走路|等车|间隔)[^;。，,]{0,16}$", before
        ) or re.match(r"\s*(?:walk|wait|步行|等车)", after):
            continue
        if re.search(
            r"(?:within|at most|up to|no more than|max(?:imum)?\.?(?: commute)?|"
            r"不[能得]?超过|最多|上限|不多于|至多|控制在|通勤(?:时间)?|"
            r"commute(?: of)?|≤)\s*(?:of |为|是)?\s*$",
            before,
        ) or re.match(r"\s*(?:max(?:imum)?\b|or less|commute\b|以?内|之内|上限)", after):
            terms.append(match[1])
    return _one(terms)


def schedule_limits(text: str) -> dict:
    """Common explicit trip constraints for both proposed and still-unnamed trips."""
    changes = {}
    # Uncertainty about a campus does not negate an independent mode restriction.
    mode_text = re.sub(r"\bnot (?:sure|certain|decided|yet)\b", "", text)
    if not re.search(
        r"\b(?:bus(?:es)?|ferry|lirr|sir|mnr|railroad|not|avoid|except)\b|"
        r"公交|巴士|轮渡|火车|不只|不是只|不坐地铁",
        mode_text,
    ) and re.search(
        r"\b(?:subway[ -]only|only (?:the )?subway|by subway|subway commute)\b|"
        r"只(?:坐|乘坐?|用|搭乘?)地铁|仅限地铁",
        mode_text,
    ):
        changes["modes"] = ["subway"]
    transfers = re.findall(rf"(?<![a-z0-9])({_N})[ -]*(?:transfers?\b|次?换乘)", text)
    transfers += re.findall(rf"换乘\s*(?:不超过|最多|至多)?\s*({_N})\s*次", text)
    if re.search(r"不换乘|零换乘|无换乘|不转车|without (?:a )?transfer|nonstop only", text):
        transfers.append("0")
    count = _one(transfers)
    if count is not None and not re.search(
        r"at least|or more|至少|以上|少换乘|fewer than|less than", text
    ):
        changes["max_transfers"] = count
    if not re.search(
        r"地铁|轮渡|火车|不只|不是只|\b(?:subway|ferry|lirr|sir|mnr|railroad|not|avoid|except)\b",
        mode_text,
    ) and re.search(
        r"\b(?:bus[ -]only|only (?:the )?bus|by bus)\b|只(?:坐|乘坐?|用|搭乘?)(?:公交|巴士)",
        mode_text,
    ):
        changes["modes"] = ["bus"]
    # Access radius is distinct from total trip time. Retain an explicit limit
    # even when it equals the route scanner's default.
    walk = re.findall(
        r"(?:最多步行|步行(?:最多|不超过|上限)?|(?:walk(?:ing)?|on foot) (?:up to|at most)|"
        r"(?:maximum|max) walk(?:ing)?(?: distance)?(?: of)?)\s*(\d+(?:\.\d+)?)\s*"
        r"(公里|千米|米|km|kilomet(?:er|re)s?|m|met(?:er|re)s?)(?![a-z])",
        text,
    )
    if len(walk) == 1:
        amount, unit = walk[0]
        changes["walk_m"] = round(
            float(amount) * (1000 if unit.startswith(("k", "公", "千")) else 1)
        )
    if (minutes := _minutes(text)) is not None:
        changes["limit_min"] = minutes
    return changes


def matched_months(pair: Comparison | None) -> Dates | None:
    """Only whole, like-for-like calendar months can use the official YoY summary."""
    if not pair or pair.overlap:
        return None
    a, b = pair.before, pair.after
    year, first = int(b.start[:4]), int(b.start[5:7])
    size = int(b.end_inclusive[5:7]) - first + 1
    if size < 1 or year <= 1 or b != calendar_span(year, first, size):
        return None
    return b if a == calendar_span(year - 1, first, size) else None


_CJTP = re.compile(
    r"\b(?:CJTP|customer journey time performance)\b|乘客行程准时率|旅程时间达标率", re.I
)


_AMOUNT = r"(\d+(?:,\d{3})*(?:\.\d{1,2})?)"
_RELATIVE = re.compile(
    rf"(?:(?P<up>增加|提高|追加|上调|加(?:上)?|(?<!最)多(?:花|付|出|给|支出|投入)?|raise|increase|add|extra)|"
    rf"(?P<down>减少|降低|下降|下调|削减|(?<!最)少(?:花|付|出)?|减|reduce|decrease|lower|cut))"
    rf"\s*(?:(?:我的?|the |my )?(?:月?预算|budget))?\s*(?:了|"
    rf"by\s+)?\s*[$￥]?\s*{_AMOUNT}\s*(%|美元|美金|元|dollars?|usd|"
    rf"percent)?|"
    rf"(?:\$\s*)?{_AMOUNT}\s*(%|dollars?|usd|percent)?\s*(more|less|extra)\b",
    re.I,
)


def budget_edit(text: str, base: float | None) -> float | None:
    """Only the user's own constraint is an operand. Never read a market result."""
    if re.search(r"押金|水电|年预算|每年|deposit|utilities|annual budget|per year", text, re.I):
        return None
    matches = list(_RELATIVE.finditer(text))
    if len(matches) != 1:
        return None
    m = matches[0]
    if re.match(r"\s*(?:分钟|人|次|站|条|min|transfer|hour|room|day)", text[m.end() :], re.I):
        return None
    if (m[4] or m[6] or "").lower() in {"%", "percent"} and not re.search(
        r"预算|budget|租金|rent|花|spend", text, re.I
    ):
        return None
    if not (m[4] or m[6] or "$" in m[0] or re.search("预算|budget", text, re.I)):
        return None
    if not base:
        raise InvalidAction("A relative budget needs an existing monthly limit. Ask for it.")
    n = Decimal((m[3] or m[5]).replace(",", ""))
    old = Decimal(str(base))
    if (m[4] or m[6] or "").lower() in {"%", "percent"}:
        n = old * n / 100
    value = old - n if m[2] or (m[7] or "").lower() == "less" else old + n
    if not 0 < value <= 1000000:
        raise InvalidAction("Check the revised monthly budget with the user.")
    return float(round(value, 2))


def stated_budget(text: str) -> float | None:
    if not re.search(
        (
            r"预算|每人每月|月租|每月|budget|per month|monthly|a month|(?:raise|"
            r"increase|reduce|lower|change) (?:it )?to"
        ),
        text,
        re.I,
    ) or re.search(
        (
            r"押金|水电|年预算|每年|deposit|utilities|annual budget|per year|费用|"
            r"fees?|excluding rent|(?:\d)\s*k\b"
        ),
        text,
        re.I,
    ):
        return None
    values = {
        float(v.replace(",", ""))
        for v in re.findall(
            (
                rf"(?:\$\s*|(?:预算|budget)\s*(?:是|为|is |of |to |改为|改到|增加到|"
                rf"提高到)?\s*){_AMOUNT}(?![\d,.]\d|\d|%|\s*(?:人|分钟|次|min))"
            ),
            text,
            re.I,
        )
    }
    values.update(
        float(v.replace(",", ""))
        for v in re.findall(rf"{_AMOUNT}\s*(?:美元|美金|dollars?|usd)", text, re.I)
    )
    return values.pop() if len(values) == 1 else None


def bind_limits(q: Transit, message: str, previous: Transit | None) -> Transit:
    if (
        q.operation == "history"
        and q.kind == "reliability"
        and q.mode in {None, "subway", "bus"}
        and q.metric == "journey"
        and _CJTP.search(message)
        and not re.search(
            r"\b(?:journey|mins?|minutes?|not|without|exclude)\b|行程|旅程|分钟|而非|不要",
            _CJTP.sub("", message),
            re.I,
        )
    ):
        # These two official fields have different units and opposite directions of merit.
        # Leave separate proposals intact when both measures are requested.
        return q.model_copy(update={"metric": "cjtp"})
    if q.operation == "history" and q.kind in {"monthly", "yoy"}:
        # Both projections are the same official system series. A paired projection
        # retains the monthly cells *and* computes the two totals before pagination.
        # Do not substitute a different series for station, daily or route demand.
        target = matched_months(dates(message)[1])
        if target and (
            q.kind == "yoy"
            or re.search(
                r"同比|变化|百分|增长|总量|总数|合计|增幅|降幅|%|\b(?:totals?|change|percent\w*|yoy|growth)\b",
                message,
                re.I,
            )
        ):
            return q.model_copy(
                update={
                    "kind": "yoy",
                    "start": target.start,
                    "end": target.end_inclusive,
                    "months": None,
                }
            )
    if q.operation not in {"compare", "journey"}:
        return q
    text = message.casefold()
    changes = {}
    if q.mode and not q.modes:
        changes["modes"] = [q.mode]
    changes.update(schedule_limits(text))
    if q.operation != "compare":
        changes.pop("limit_min", None)
    else:
        minutes = changes.get("limit_min")
        # Origin filters are optional. Applying an unrelated borough hides otherwise
        # eligible routes before they can be evaluated. Preserve inherited geography.
        if (
            q.borough
            and not (q.origins or q.origin or q.districts)
            and q.borough not in extract(message).parents
        ):
            changes["borough"] = previous.borough if previous else None
        prior = previous.criteria if previous else None
        delta = budget_edit(text, prior.budget if prior else None)
        amount = delta or stated_budget(text)
        if q.criteria or prior:
            c = q.criteria or prior or Criteria()
            updates = {}
            if (
                prior
                and prior.rent
                and not re.search(
                    (
                        r"不考虑租金|取消预算|去掉预算|不限预算|no budget|drop (?:the )?(?:rent|"
                        r"budget)|ignore (?:the )?(?:rent|budget)|"
                        r"without (?:a )?budget"
                    ),
                    text,
                )
            ):
                updates.update(rent=True, budget_basis=prior.budget_basis, budget=prior.budget)
                if not re.search(
                    r"合租|两人|个人住|独住|室友|平摊|分享|roommate|"
                    r"sharing|alone|solo|people|split",
                    text,
                ):
                    updates.update(people=prior.people, solo=prior.solo)
                if not re.search(r"居|卧|房型|开间|studio|bedroom|\bbr\b|独住|alone|solo", text):
                    updates["bedrooms"] = prior.bedrooms
            if amount:
                updates.update(budget=amount, rent=True)
            if re.search(r"两个人|两人|二人|two (?:people|of us)|split .{0,12}two ways", text):
                updates.update(people=2, solo=False)
            if re.search(r"独住|一个人住|liv(?:e|ing) alone|go solo", text) and not re.search(
                r"比较|对比|比较一下|compare|versus|\bvs\b|不想独住|不要独住", text
            ):
                updates.update(people=1, solo=False)
            rooms = _one(re.findall(rf"({_N})[ -]*(?:居室?|卧室?|bedrooms?\b|br\b)", text))
            if rooms is not None and rooms <= 4:
                updates["bedrooms"] = [rooms]
            if re.search(r"优先(?:考虑)?安静|安静优先|prioriti[sz]e quiet|quiet first", text):
                updates.update(noise=True, order="noise")
            if re.search(r"(?:通勤.{0,6}(?:稍长|长一点|略长)|slightly longer commute)", text):
                updates["soft_commute"] = True
                if previous and minutes is None:
                    changes["limit_min"] = previous.limit_min
            n = roommates(text)
            if n is not None and not re.search(
                r"\b(?:not|at most|at least|up to)\s+\w+\s+room|(?:最多|至少|不是).{1,3}室友",
                text,
            ):
                updates["people"] = n + 1
                if n == 0:
                    updates["solo"] = False
            # A single concern can select two distinct datasets. Never turn off
            # one implicitly when the user specified an agency or measure.
            if not re.search(
                r"311|hpd|投诉|违规|requests?|violations?|n't|\bnot\b|不要去掉|别去掉|保留供暖",
                text,
            ) and re.search(
                r"(?:不(?:再)?考虑|去掉|移除)\s*(?:供暖|暖气)|"
                r"\b(?:ignore|drop|remove) (?:the )?heat(?:ing)?\b",
                text,
            ):
                # Bind this explicit withdrawal on every proposal in this turn,
                # including a full restatement or an echo of the old selectors.
                updates.update(heat=False, heat_requests=False)
                if c.order == "heat":
                    updates["order"] = "time"
            if (
                c.noise
                and not re.search(r"\bnot\b|不要|不再|别|同时优先", text)
                and re.search(
                    r"(?:先看|优先看?|优先考虑)(?:住宅)?噪[音声]|(?:住宅)?噪[音声]优先|"
                    r"\b(?:prioriti[zs]e (?:residential )?noise|(?:residential )?noise first)\b",
                    text,
                )
            ):
                updates["order"] = "noise"
            if re.search(
                r"\b(?:my own|per person|each person|my share|personal (?:monthly )?budget)\b|"
                r"每人|人均|我的月预算|我个人|个人(?:月租|月?预算)",
                text,
            ):
                updates["budget_basis"] = "person"
            if re.search(
                r"\b(?:household|combined|total) (?:monthly )?budget\b|"
                r"家庭(?:月)?预算|总预算|合计预算",
                text,
            ):
                updates["budget_basis"] = "household"
            if (
                re.search(r"\b(?:no more than|at most|within)\b|不能超过|不得超过|必须在", text)
                and minutes is not None
                and not re.search(r"flexib|ideally|preferably|可放宽|最好|尽量", text)
            ):
                updates["soft_commute"] = False
            if re.search(
                r"\b(?:hard|strict) (?:monthly )?(?:cap|budget)|"
                r"预算.{0,8}(?:最多|不超过)|每人每月最多",
                text,
            ):
                updates["soft_budget"] = False
            if updates:
                changes["criteria"] = {**c.model_dump(), **updates}
    if not changes:
        return q
    try:
        return Transit.model_validate({**q.model_dump(exclude_unset=True), **changes})
    except ValueError:
        raise InvalidAction(
            "Check user constraints. Do not substitute defaults for unsupported limits."
        ) from None
