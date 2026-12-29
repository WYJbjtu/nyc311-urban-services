"""Validate consequential campus choices before a proposed timetable read."""

import re
from functools import cache

from pydantic import ValidationError

from backend.app.ai import decision_checks, periods, places, temporal
from backend.app.ai.discovery import longer_name
from backend.app.ai.geography import PARENT, PublicArea, extract
from backend.app.ai.places import Landmark
from backend.app.ai.transit_tools import Transit


@cache
def _campuses() -> dict[frozenset[Landmark], list[str]]:
    # Group aliases by actual verified sites, not by spelling or the first search hit.
    groups: dict[frozenset[Landmark], list[str]] = {}
    for alias, sites in places._index()[1].items():
        if len(sites) > 1 and all(
            re.search(r"university|college|campus|school", p.name, re.I) for p in sites
        ):
            groups.setdefault(frozenset(sites), []).append(alias)
    return groups


def _qualifiers(sites: frozenset[Landmark], parents: list[str], text: str) -> set[Landmark]:
    # Also recognize short answers to an earlier question, e.g. “Rose Hill” or
    # “Tandon”, without treating them as citywide aliases for the institution.
    chosen = set()
    for alias, hits in places._index()[1].items():
        if len(hits) != 1 or not hits <= sites:
            continue
        for parent in parents:
            if alias.startswith(parent) and (name := alias[len(parent) :].strip()):
                if re.search(r"(?<![a-z])" + re.escape(name) + r"(?![a-z])", text):
                    chosen.update(hits)
    return chosen


def pending_hints(message: str) -> list[str]:
    """On direct clarification there may be no typed trip yet. Retain only public
    catalogue alternatives in mention order and explicit departure clock literals.
    Never copy a previous question or assert which endpoint the user selected.
    """
    pattern, aliases = places._index()
    names = [
        " / ".join(sorted(site.name for site in aliases[m[0]]))
        for m in pattern.finditer(places._normalize(message))
    ]
    clocks = re.findall(
        r"(?<!\d)(?:(?:[01]?\d|2[0-3]):[0-5]\d(?:\s*[ap]m)?|(?:1[0-2]|[1-9])\s*[ap]m\b|"
        r"(?:上午|下午|早|晚)?[一二三四五六七八九十\d]{1,2}点半?)(?!\d)",
        message,
        re.I,
    )
    return list(dict.fromkeys([*names, *clocks])) if names else []


_DAYS = {
    "weekday": r"\bweekdays?\b|工作日",
    "saturday": r"\bsaturdays?\b|(?:星期|周)六",
    "sunday": r"\bsundays?\b|(?:星期|周)[日天]",
    "weekend": r"\bweekends?\b|周末",
}
_CLOCK = re.compile(r"(?<!\d)([01]?\d|2[0-3]):([0-5]\d)(?:\s*([ap]m))?(?!\d)")
# A new instruction can supersede a previous restriction without supplying a new
# numeric limit. Leave those edits to the planner, never copy their raw text.
_EDITS = {
    "modes": r"\b(?:bus(?:es)?|ferry|rail|lirr|mnr|sir|any mode|subway (?:too|instead))\b|"
    r"公交|巴士|不限方式|地铁也|改.{0,4}地铁",
    "max_transfers": r"(?:unlimited|more|any|allow|relax|drop|change|remove).{0,15}transfer|"
    r"transfers? (?:unlimited|allowed)|(?:不限|增加|取消|放宽).{0,6}(?:换乘|转车)|换乘不限",
    "limit_min": r"(?:drop|relax|remove).{0,12}time limit|取消.{0,4}通勤上限|"
    r"通勤.{0,10}\d+\s*分钟|\d+\s*min\w* commute",
    "time": r"\b(?:earlier|later|noon|midnight)\b|\d\s*(?:am|pm|点)|提前|推迟",
}


def pending_limits(message: str, prior: Transit | None) -> Transit | None:
    """Store only explicit public scheduling fields, even before a trip is proposed."""
    text = message.casefold()
    patch = (
        prior.model_dump(exclude_unset=True, include={*_EDITS, "day", "date", "walk_m"})
        if prior
        else {}
    )
    for key, pattern in _EDITS.items():
        if re.search(pattern, text):
            patch.pop(key, None)
    patch.update(decision_checks.schedule_limits(text))
    base = prior.criteria if prior else None
    try:
        revised = decision_checks.budget_edit(text, base.budget if base else None)
    except decision_checks.InvalidAction:
        revised = None
        # An increment without its base is never an absolute limit.
        text_budget = None
    else:
        text_budget = decision_checks.stated_budget(text)
    if revised and base:
        patch["criteria"] = {**base.model_dump(exclude_unset=True), "budget": revised}
    elif amount := text_budget:
        patch["criteria"] = {
            "rent": True,
            "budget": amount,
            "budget_basis": "household"
            if re.search("家庭预算|总预算|household budget", text)
            else "person",
        }
    elif prior and prior.criteria:
        patch["criteria"] = prior.criteria.model_dump(exclude_unset=True)
    clocks = _CLOCK.findall(text)
    if clocks:
        patch.pop("time", None)
    if len(clocks) == 1 and not re.search(r"\b(?:arriv\w*|reach|by \d)|到达|抵达|前到", text):
        hour, minute, suffix = clocks[0]
        h = int(hour)
        if suffix or re.search("下午|晚上", text):
            h = h % 12 + (0 if suffix == "am" else 12)
        patch["time"] = f"{h:02}:{minute}"
    days = [key for key, pattern in _DAYS.items() if re.search(pattern, text)]
    dates = re.findall(r"(?<!\d)20\d\d-\d\d-\d\d(?!\d)", text)
    if not dates:
        # Reuse the application's English/Chinese calendar parser. A month, range
        # or relative phrase does not establish an exact service date.
        try:
            span = periods.parse(text, None).dates
        except ValueError:
            span = None
        if span and span.start == span.end_inclusive:
            dates = [span.start]
    if days or dates:
        patch.pop("day", None)
        patch.pop("date", None)
        if len(dates) == 1 and temporal.iso_day(dates[0]):
            patch["date"] = dates[0]
        elif len(days) == 1 and not dates:
            patch["day"] = days[0]
    try:
        return Transit.model_validate(patch) if patch else None
    except ValidationError as exc:
        # Never clamp an out-of-range value, or lose independent valid constraints.
        for error in exc.errors():
            patch.pop(error["loc"][0], None)
        return Transit.model_validate(patch) if patch else None


def resume_limits(q: Transit, message: str, pending: Transit | None) -> Transit:
    if not pending or q.operation not in {"journey", "compare"}:
        return q
    selectors = pending_limits(message, pending)
    if not selectors:
        return q
    patch = selectors.model_dump(exclude_unset=True)
    if q.operation != "compare":
        patch.pop("limit_min", None)
        patch.pop("criteria", None)
    elif "criteria" in patch and q.criteria:
        patch["criteria"] = {**q.criteria.model_dump(), **patch["criteria"]}
    if "day" in patch:
        patch.update(date=None, typical=True)
    elif "date" in patch:
        patch.update(day=None, typical=False)
    if "modes" in patch:
        patch["mode"] = None
    return Transit.model_validate({**q.model_dump(exclude_unset=True), **patch})


def confirm(
    q: Transit,
    message: str,
    previous: Transit | None,
    candidates: dict[str, PublicArea],
    hints: list[str] | None = None,
) -> tuple[Transit, tuple[str, str] | None]:
    """A more specific model-provided selector is not user authorization to pick a site."""
    if q.operation not in {"journey", "compare"}:
        return q, None
    text = places._normalize(message)
    pattern, aliases = places._index()
    mentions = list(pattern.finditer(text))

    def identities(name: str | None) -> set[Landmark]:
        if not name:
            return set()
        if name in candidates:
            name = candidates[name].name
        if name.startswith("place:"):
            from backend.app.services.transit_geo import _public

            return {p for group in _campuses() for p in group if _public(p)["id"] == name}
        label, _, borough = name.partition(",")
        matches = aliases.get(places._normalize(label), set())
        return {p for p in matches if not borough or borough.strip().upper() == p.borough}

    for sites, parents in _campuses().items():
        broad = next((m for m in mentions if m[0] in parents), None)
        # A fully restated proposal can use a civic venue's name for a campus.
        # Bind a pending institution to its original role, never to mention order.
        roles = ("origin", "destination")
        pending_fields = [
            k for k in roles if previous and identities(getattr(previous, k)) == sites
        ]
        if previous and broad is None and not pending_fields:
            # A correction can name a sibling of the *selected* campus without
            # repeating the institution. Match it only in that endpoint's group.
            corrected = _qualifiers(sites, parents, text)
            if len(corrected) == 1 and not re.search(
                r"\b(?:not|no|unsure|instead of)\b|不|或|没定", text
            ):
                pending_fields = [k for k in roles if identities(getattr(previous, k)) & sites]
        campus = bool(re.search(r"校区|(?<![a-z])campus(?![a-z])", text))
        offered = hints and " / ".join(sorted(p.name for p in sites)) in hints
        qualifier = (
            _qualifiers(sites, parents, text)
            if broad is None and (pending_fields or offered)
            else set()
        )
        if not pending_fields and campus and qualifier and offered:
            # Direct model clarification had no typed trip. Require both a verified
            # set of prior alternatives and an endpoint matching this clarification.
            pending_fields = [
                k
                for k in roles
                if (found := identities(getattr(q, k)))
                and (
                    found & sites
                    or any(
                        found & aliases[m[0]] and _qualifiers(sites, parents, m[0]) & qualifier
                        for m in mentions
                    )
                )
            ]
            if not pending_fields:
                return q, (
                    "请说明校区是起点还是终点，并确认另一端的公共地点。",
                    "Is the campus the origin or destination, and what is the other public stop?",
                )
        if len(pending_fields) > 1:
            return q, (
                "请分别确认起点和终点的校区。",
                "Which campus is the origin and which is the destination?",
            )
        pending = bool(pending_fields)
        field = (
            pending_fields[0]
            if pending
            else ("origin" if identities(q.origin) & sites else "destination")
        )
        proposed = identities(getattr(q, field))
        prior = identities(getattr(previous, field)) if previous else set()
        explicit = {p for m in mentions if len(aliases[m[0]]) == 1 for p in aliases[m[0]] & sites}
        if broad is None and not pending and not (len(explicit) == 1 and proposed & sites):
            continue
        if not proposed & sites:
            if broad and (
                longer_name(broad[0], text[broad.end() :])
                or any(
                    key.endswith(f" {broad[0]} station")
                    and text[: broad.end()].endswith(key.removesuffix(" station"))
                    for key in aliases
                )
            ):
                # A named hospital, library or stop (8 St-NYU) isn't a campus.
                continue
            if pending and not broad and any(aliases[m[0]] & proposed for m in mentions):
                # An explicit campus qualifier disambiguates a shared name. Without
                # that qualifier, only an unambiguous replacement may bypass the choice.
                if not qualifier or (
                    not campus and re.search(r"改去|换成|改到|instead|rather than|replace", text)
                ):
                    continue
                if not campus:
                    qualifier = set()
        # Do not treat the other endpoint (e.g. Lincoln Center or a borough)
        # as a qualifier. After a clarification a standalone choice is sufficient.
        local = text[broad.end() :] if broad else text
        if broad:
            local = re.split(r"\b(?:from|to)\b|出发|前往", local, maxsplit=1)[0]
        selected = explicit or (_qualifiers(sites, parents, local) if broad else qualifier)
        if not selected and (
            not broad or re.match(r"\s*(?:campus )?(?:in )?" + PARENT.pattern, local, re.I)
        ):
            boroughs = extract(local).parents
            selected = {p for p in sites if p.borough in boroughs}
        uncertain = re.search(
            r"不清楚|不知道|不确定|未定|还没|\b(?:unknown|unsure|not sure|undecided|"
            r"have not|havent|do not know|dont know|not yet)\b",
            text,
        )
        if uncertain and (broad or pending):
            # A speculative qualifier ("not sure if it's Tandon") isn't a selection.
            selected = set()
        elif not selected and len(prior) == 1 and prior <= sites and not uncertain:
            selected = prior
        if len(selected) == 1:
            site = next(iter(selected))
            # Keep a consistent candidate handle and its provenance when possible.
            if proposed != selected:
                q = q.model_copy(update={field: f"{site.name}, {site.borough.title()}"})
            continue
        # Store the unresolved institution, never the guessed campus, for a sparse edit.
        q = q.model_copy(update={field: next((name for name in parents if name.isascii()), None)})
        labels = " · ".join(sorted(f"{p.name} ({p.borough.title()})" for p in sites))
        return q, (
            f"你指的是哪个校区？{labels}。也可以指定其他公共地点。",
            f"Which campus do you mean? {labels}, or another public landmark?",
        )
    return q, None
