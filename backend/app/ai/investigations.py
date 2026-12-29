"""Branch-local investigations. Retrieve by intent before inference, not transcript recency."""

import re
from dataclasses import dataclass, replace

from backend.app.ai import temporal
from backend.app.ai.contracts import Dates
from backend.app.ai.decisions import Context, Reply, Trace
from backend.app.ai.geography import PARENT
from backend.app.ai.meaning import (
    ALIASES,
    CHALLENGE,
    CROSS,
    EDIT,
    EXCLUDE,
    FACETS,
    LABEL,
    LABELS,
    NEW,
    REFERENCE,
    RESET,
    Objective,
    delivery_issue,
    objective,
    supplied_example,
    window,
)
from backend.app.ai.metrics import Metric, resolve
from backend.app.ai.presentation import display_request
from backend.app.ai.semantic import EDITION, SOURCE, InvalidAction, Query, Table


@dataclass(frozen=True)
class Finding:
    # Only resolved facts are recallable. Model interpretations and hypotheses
    # are deliberately NOT facts, including when displayed alongside a citation.
    id: str
    metrics: tuple[Metric, ...]
    depends: tuple[str, ...]


@dataclass(frozen=True)
class Investigation:
    id: int
    objective: Objective
    scope: Query | None
    context: Context
    evidence: tuple[Table, ...]
    findings: tuple[Finding, ...]
    status: str
    versions: tuple["Investigation", ...] = ()


@dataclass
class Route:
    objective: Objective
    context: Context
    evidence: list[Table]
    archive: tuple[Investigation, ...]
    selected: Investigation | None
    ambiguous: bool = False
    correction: bool = False
    reset_previous: bool = False
    parent: int | None = None

    def source(self, previous: Context) -> Context:
        """Use selectors from the referenced branch, never overlay the latest task on it."""
        if self.reset_previous or self.objective.mode in {"cross", "recheck"}:
            return self.context
        if self.selected and (
            self.selected.id != previous.active
            or self.objective.mode == "recall"
            or all(p is not self.selected for p in self.archive)
        ):
            return self.context
        return previous

    def save(self, reply: Reply, context: Context, kept: list[Table]) -> tuple[Investigation, ...]:
        x = reply.execution
        if (
            (
                x.purpose == "discuss"
                or self.objective.mode in {"discuss", "recall", "continue"}
                and self.selected
                and not any(not t.reused for t in reply.evidence)
            )
            and not x.tool_calls
            and not self.correction
        ):
            # A reference to a particular past version also anchors the next
            # pronoun. Keep the other versions, not the latest model narrative.
            if self.selected and self.objective.mode != "cross":
                p = self.selected
                latest = next((item for item in self.archive if item.id == p.id), None)
                # A redraw changes the active projection, not the observations or
                # the previous immutable conversation snapshot. Keep it on this branch.
                projected = p
                if reply.views and reply.status in {"success", "partial"}:
                    projected = replace(
                        p, context=p.context.model_copy(update={"views": reply.views})
                    )
                if latest and latest is not p:
                    other = tuple(
                        replace(item, versions=())
                        for item in (*latest.versions, latest)
                        if item is not p
                    )
                    return (
                        *[item for item in self.archive if item.id != p.id],
                        replace(projected, versions=other[-3:]),
                    )
                if projected is not p:
                    return tuple(projected if item is p else item for item in self.archive)
            return self.archive
        # Non-311 tools have no E tables. Keep selectors and the local-only timetable
        # plan, never live results, market rows, classifications or generated prose.
        measured = any(
            (
                reply.evidence,
                reply.transit,
                reply.housing,
                reply.profiles,
                reply.studies,
                reply.rentals,
            )
        )
        if not measured and not reply.pending and not context.unfinished:
            return self.archive
        prev = self.selected
        if prev is None and self.parent and reply.transit and x.relation == "modify":
            # A typed previous: edit can establish continuity after language resolution.
            prev = next((p for p in self.archive if p.id == self.parent), None)
            if prev:
                x.investigation = prev.id
                x.recalled = [prev.id]
        index = x.investigation
        if prev and prev.id != index:
            prev = None
        scope = primary(reply) or (prev.scope if prev else None)
        context.active = index
        facts = []
        if reply.references and x.validated:
            metrics = tuple(resolve(reply.evidence, r) for r in dict.fromkeys(reply.references))
            ids = {t.id for t in reply.evidence if t.reused}
            ids.update(ref.partition(".")[0] for op in x.timeline for ref in op.get("inputs", []))
            parents = tuple(
                f.id
                for parent in self.archive
                for inv in (*parent.versions, parent)
                for f in inv.findings
                if any(m.ref.split(".")[0] in ids for m in f.metrics)
            )
            facts.append(Finding(f"I{index}:F{x.turn_id[:8]}", metrics, parents))
        # Editing a recalled version must not silently erase the newer siblings.
        latest = next((item for item in self.archive if item.id == index), None)
        history = (
            (*latest.versions, replace(latest, versions=()))[-3:]
            if latest and self.objective.mode != "recheck"
            else ()
        )
        current = Investigation(
            index, self.objective, scope, context, tuple(kept), tuple(facts), reply.status, history
        )
        # Flatten versions, never retain an unbounded linked list.
        return (*[p for p in self.archive if p.id != index], current)[-6:]


def primary(reply: Reply) -> Query | None:
    qs = [t.query for t in reply.evidence if t.query and not t.reused] or [
        t.query for t in reply.evidence if t.query
    ]
    if not qs:
        return None
    source = next((q for q in qs if q.baseline), qs[0])
    if len(qs) > 1 and all(
        q.boroughs and q.model_dump(exclude={"boroughs"}) == source.model_dump(exclude={"boroughs"})
        for q in qs
    ):
        source = source.model_copy(
            update={"boroughs": list(dict.fromkeys(b for q in qs for b in q.boroughs))}
        )
    return source


def score(inv: Investigation, text: str, o: Objective) -> int:
    # Rank only already selected public identifiers for an explicit recall. No
    # retrieval, coordinate matching or new analytical action is decided here.
    # Incidental retained selectors (e.g. a commute retained after a live check)
    # must not make the service-check branch win a recall of the original trip.
    observed = sum(s.startswith("T") for s in inv.context.previous_sources)
    selectors = inv.context.previous_transit[:observed]
    names: list[str | None] = [p.name for p in inv.context.places]
    for action in selectors:
        names.extend([action.origin, action.destination, action.station, action.route])
        names.extend(action.origins)
    weight = (
        8
        if any(
            name
            and len(name) > 1
            and re.search(rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])", text, re.I)
            for name in names
        )
        else 0
    )
    if any(t.operation in {"journey", "compare"} for t in selectors) and re.search(
        r"通勤|\bcommut(?:e|ing)\b", text, re.I
    ):
        weight += 4
    q = inv.scope
    if not q:
        return weight
    if o.boroughs:
        weight += 5 if set(o.boroughs) == set(q.boroughs) else -1
    if o.period and o.period == window(q):
        weight += 4
    if o.comparison and q.baseline == o.comparison.before and window(q) == o.comparison.after:
        weight += 5
    terms = {LABELS[m[0].lower()] for m in LABEL.finditer(text)}
    if re.search(r"供暖|暖气|heating|\bheat\b", text, re.I):
        terms.add("HEAT/HOT WATER")
    if terms.intersection(q.categories):
        weight += 7
    if re.search("parking|停车", text, re.I) and q.exclude:
        weight += 3
    if re.search(r"构成|结构|mix|composition", text, re.I) and "category" in q.group_by:
        weight += 3
    if re.search("贡献|增量|contribut", text, re.I) and q.baseline:
        weight += 4
    return weight


def related_subjects(text: str, archive: tuple[Investigation, ...]) -> list[Investigation]:
    """Partial subject references can identify a prior branch, never a new filter.

    Only used on explicit returns with no stronger anchor. If several branches
    share a term, the user must choose; recency isn't evidence of identity.
    """
    if re.search(r"\blast finding\b|刚才|刚刚|上次|上面", text, re.I):
        return []  # Explicit recency wins over a fragment of an unrelated label.
    words = set(re.findall(r"[a-z]{4,}", text.lower())) - {
        "complaint",
        "complaints",
        "request",
        "requests",
        "report",
        "reports",
        "service",
        "from",
        "with",
        "other",
        "about",
        "general",
        "problem",
        "issue",
    }
    matches = []
    for inv in archive:
        if not inv.scope or not inv.scope.categories:
            continue
        names = [c.casefold() for c in inv.scope.categories]
        for alias, label in ALIASES.items():
            if label.casefold() in names:
                names.append(alias)
        if any(
            words.intersection(re.findall(r"[a-z]{4,}", name))
            or (re.fullmatch(r"[\u3400-\u9fff]{2,}", name) and name[-2:] in text)
            for name in names
        ):
            matches.append(inv)
    return matches


def stale(inv: Investigation) -> bool:
    # Revalidate the objective against ACTUALLY published evidence. Re-resolve
    # identities too; equality of two numerical values alone is insufficient.
    # View-only replies can have no prose citations. They still depend on the
    # published tables and the running server's pinned edition.
    shown = [t for t in inv.evidence if t.id in inv.context.previous_sources]
    if any(t.edition != EDITION or t.dataset != SOURCE for t in shown):
        return True
    if inv.status == "success" and delivery_issue(inv.objective, shown, inv.context.cited_cells):
        return True
    try:
        return any(resolve(shown, m.ref) != m for f in inv.findings for m in f.metrics)
    except InvalidAction:
        return True


def retire(
    archive: tuple[Investigation, ...], root: Investigation, invalid: bool, x: Trace
) -> tuple[Investigation, ...]:
    """Quarantine the affected version and downstream contrasts, drills and findings."""
    removed = {t.id for t in root.evidence if t.id in root.context.previous_sources}
    claims = {f.id for f in root.findings}
    changed = True
    while changed:
        size = len(removed) + len(claims)
        for inv in [v for parent in archive for v in (*parent.versions, parent)]:
            for t in inv.evidence:
                refs = (
                    [t.contrast.before, t.contrast.after]
                    if t.contrast
                    else [t.query.focus]
                    if t.query and t.query.focus
                    else []
                )
                if any(ref.partition(".")[0] in removed for ref in refs):
                    removed.add(t.id)
            for f in inv.findings:
                if claims.intersection(f.depends) or any(
                    m.ref.partition(".")[0] in removed for m in f.metrics
                ):
                    claims.add(f.id)
                    removed.update(m.ref.partition(".")[0] for m in f.metrics)
        changed = size != len(removed) + len(claims)
    (x.invalidated if invalid else x.superseded).extend(sorted(claims | removed))
    return tuple(
        inv
        for inv in archive
        if inv.id != root.id
        and not any(t.id in removed for v in (*inv.versions, inv) for t in v.evidence)
        and not any(f.id in claims for v in (*inv.versions, inv) for f in v.findings)
    )


def route(text: str, archive: tuple[Investigation, ...], previous: Context, x: Trace) -> Route:
    o = objective(text)
    x.investigation = max((p.id for p in archive), default=0) + 1
    empty = Route(o, Context(), [], archive, None)
    if supplied_example(text):
        o.mode = "discuss"
        empty.reset_previous = True
        return empty
    if NEW.search(text):
        empty.reset_previous = True
        return empty
    empty.parent = previous.active
    if not archive:
        if previous.assumptions and not re.search(
            r"那|改|如果|换|\b(?:instead|that|what if|same|it)\b", text, re.I
        ):
            return empty
        empty.context = previous
        return empty
    if previous.pending and previous.pending.slot != "goal" and not REFERENCE.search(text):
        empty.context = previous
        x.investigation = previous.active or x.investigation
        return empty
    active = next((p for p in archive if p.id == previous.active), archive[-1])
    explicit = bool(REFERENCE.search(text))
    cross = bool(CROSS.search(text))
    check_text = re.sub(
        r"(?:不(?:需要|用|要|必)|无需|别|do not |don't |without )\s*"
        r"(?:重新(?:查|计算)|重查|重算|rerun(?:ning)?|recalculat(?:e|ing)|query(?:ing)? again)",
        "",
        text,
        flags=re.I,
    )
    challenge = bool(CHALLENGE.search(check_text))
    fresh = bool(
        re.search(
            r"复核|重新计算|重新查|重算|再查|"
            r"\b(?:recheck|recalculate|recompute|rerun|run again|query again)\b",
            check_text,
            re.I,
        )
    )
    if (
        not (explicit or cross or challenge)
        and not any(p.id == previous.active for p in archive)
        and set(previous.goals) <= {"discussion", "explanation", "coverage"}
    ):
        # An unrelated conceptual exchange must not re-activate old tables.
        empty.context = previous
        return empty
    # A bare removal from a measured named cohort is set subtraction, not a
    # request for the named borough alone. Never turn an empty set into all NYC.
    command = text.strip().rstrip("。.!！")
    removal = EXCLUDE.match(command)
    dropping = bool(
        removal
        and active.scope
        and o.boroughs
        and set(o.boroughs) < set(active.scope.boroughs)
        and PARENT.fullmatch(command[removal.end() :].strip().upper())
    )
    if dropping:
        o.boroughs = [b for b in active.scope.boroughs if b not in o.boroughs]
    edit = bool(
        dropping
        or EDIT.search(text)
        or RESET.search(text)
        or (EXCLUDE.search(text) and o.exclude is not None)
    )
    discuss = bool(
        re.search(
            r"为什么|怎么(?:算|计算|解释|检验|验证)|分母|方法|能.{0,8}证明|因果|假设|研究设计|"
            r"局限|如何验证|\b(?:why|method|how (?:was|did|is|would|could|can)|denominator|"
            r"limitations?|hypothesis|caus\w*|study design)\b",
            text,
            re.I,
        )
    )
    # “Why need the effects be the same?” is not a request to revise filters.
    if (
        discuss
        and edit
        and not (
            EDIT.search(re.sub(r"\bsame\b|相同", "", text, flags=re.I))
            or RESET.search(text)
            or o.exclude is not None
        )
    ):
        edit = False
    follow = bool(
        re.search(
            r"(?:检验|反驳|证伪|挑战).{0,8}(?:解释|假设|结论|判断)|是否.{0,6}成立|你的(?:解释|分析|判断)|"
            r"(?:总结|概括|复述).{0,6}(?:发现|结论|结果)|进一步研究|深入分析|"
            r"\b(?:your (?:explanation|hypothesis|conclusion)|dig deeper|still holds?|"
            r"summari[sz]e (?:the |your )?(?:findings|conclusion|results))\b|"
            r"刚才|这个|该比例|那个|这些|接着|继续|这(?:个|种|一|些|样|两)|再看|其中|"
            r"上个?月|前一个月|上季度|呢[？?]?$|^(?:and |what about |how about |now )|"
            r"\b(?:that|those|these|it|this|them|previous month|prior month|next month|"
            r"again|before exclusion|how many more|how many fewer|how much more)\b",
            text,
            re.I,
        )
    )
    # A subject already present in a grouped comparison is often a request to
    # read a row, not to replace its population (which would make share 100%).
    row_reference = bool(
        active.scope
        and active.scope.baseline
        and not edit
        and not o.period
        and not o.comparison
        and re.search(
            r"两个月|两个时段|两期|百分点|both months|both periods|percentage points", text, re.I
        )
    )
    if row_reference:
        explicit = True
        if "borough" in active.scope.group_by:
            o.boroughs = None
    # A stand-alone presentation instruction has no subject of its own.
    # Only carry the active branch when the whole utterance is an edit.
    if active.scope and (display_request(text) or o.metric in {"daily", "closed_percent", "hours"}):
        remainder = re.sub(
            r"\b(?:show|display|as|a|an|the|in|line|bar|chart|plot|table|graph|please|make|"
            r"draw|use|me|only|no|just|daily|average|mean|per|calendar|day|closure|rate|"
            r"and|with|both|of|request|requests|answer|respond|reply|explain|write|simplified|"
            r"english|chinese|closed|percentage|monthly|counts?)\b|"
            r"中文|英文|英语|汉语|简体|回答|回应|回复|解释|同时|以及|并且|和|与|都要|"
            r"请|用|画|只要|换|显示|展示|做成|表格?|折线图?|柱状图?|日均|关闭率|结案率|按月|每月|"
            r"[\s。！？，,.!?%]",
            "",
            text,
            flags=re.I,
        )
        follow = follow or not remainder
    if not explicit and not edit and not challenge and not follow and not cross:
        if (
            discuss
            and len(text) > 18
            and not score(active, text, o)
            and not re.search(
                r"结论|增幅|结果|幅度|上升|下降|"
                r"the (?:result|finding|difference|increase|denominator)",
                text,
                re.I,
            )
        ):
            return empty
        if not discuss or (
            o.boroughs and active.scope and set(o.boroughs) != set(active.scope.boroughs)
        ):
            return empty
    if (
        not explicit
        and not cross
        and not challenge
        and not dropping
        and active.scope
        and o.boroughs
        and set(o.boroughs) != set(active.scope.boroughs)
        and not re.search(
            r"改|换|替换|扩展|加入|加上|instead|switch|extend|same|add|only|restrict|narrow",
            text,
            re.I,
        )
    ):
        return empty
    if explicit and not cross and not row_reference:
        if re.search("最初|最早|first (?:analysis|investigation)", text, re.I):
            active = min(archive, key=lambda p: p.id)
        else:
            choices = [p for inv in archive for p in (*inv.versions, inv)]
            scores = [score(inv, text, o) for inv in choices]
            best = max(scores)
            if best > 0:
                active = choices[len(scores) - 1 - scores[::-1].index(best)]
            elif len(archive) > 1:
                related = related_subjects(text, archive)
                if len(related) == 1:
                    active = related[0]
                elif related or re.search(
                    r"早先|更早|earlier (?:one|analysis|investigation)", text, re.I
                ):
                    empty.ambiguous = True
                    return empty
    if active.scope and not edit:
        # A named row in an already measured distribution is not an inclusion
        # filter. Keep the original population; avoid narrowing its base to 100%.
        if (
            o.categories
            and not o.period
            and not o.comparison
            and not challenge
            and o.metric in {"share", "share_delta", "rank"}
            and active.scope.group_by[-1:] == ["category"]
            and not active.scope.categories
        ):
            names = {
                r.labels[-1]
                for t in active.evidence
                if t.query
                and t.query.group_by[-1:] == ["category"]
                and t.id in active.context.previous_sources
                for r in t.rows
            }
            if set(o.categories) <= names:
                o.categories = None
                o.denominator = "all_categories"
                o.comparison = active.objective.comparison
        if o.metric == "contribution" and "borough" in active.scope.group_by:
            o.component = "borough"
            o.boroughs = active.scope.boroughs
        if (
            o.metric in {"share", "rank", "share_delta"}
            and "category" in active.scope.group_by
            and not o.denominator
        ):
            # A named subject within a distribution must not narrow its denominator.
            if o.categories and not active.scope.categories:
                o.denominator = "all_categories"
                o.boroughs = active.scope.boroughs
                if not o.period and not o.comparison:
                    o.comparison = active.objective.comparison
            elif active.scope.categories:
                o.categories = active.scope.categories
            # An unrestricted population is not an instruction to display every
            # category. In a drill the analyst still chooses the numerator.
        if o.metric == "daily" and not o.period and not o.comparison:
            o.comparison = active.objective.comparison
            o.inherit(active.scope, text)
    # Timetable plans are immutable across revisions. Don't recursively copy a
    # citywide scan just to change an indicator, budget or presentation.
    ctx = active.context.model_copy(update={"schedule": None}).model_copy(deep=True)
    ctx.schedule = active.context.schedule
    if previous.active == active.id:
        ctx.discussion_topics = previous.discussion_topics
    x.investigation = active.id
    chosen = [active]
    if cross and len(archive) > 1:
        chosen = [
            max(
                (p for p in archive if p != active),
                key=lambda p: (score(p, text, o), archive.index(p)),
            ),
            active,
        ]
        x.investigation = max(p.id for p in archive) + 1
        ctx.investigations = [mark for p in chosen for mark in p.context.investigations[-1:]]
        ctx.previous_sources = [eid for p in chosen for eid in p.context.previous_sources]
        o.mode = "cross"
    elif challenge:
        o.mode = "recheck" if fresh else "recall"
    elif edit:
        o.mode = "modify"
    elif discuss:
        o.mode = "discuss"
    elif explicit:
        o.mode = "recall"
    else:
        o.mode = "continue"
    x.relation = o.mode
    x.recalled = [p.id for p in chosen]
    ctx.referenced = x.recalled
    if cross:
        ctx.pending = None
    invalid = next((p for p in chosen if stale(p)), None)
    if invalid or (challenge and fresh):
        root = invalid or active
        archive = retire(archive, root, bool(invalid), x)
        if invalid:
            # Prefer the original user-side requirements over the bad executed defaults.
            for key in (
                *FACETS,
                "period",
                "comparison",
                "metric",
                "denominator",
                "component",
                "grain",
            ):
                if getattr(o, key) is None:
                    setattr(o, key, getattr(root.objective, key))
        o.mode = "recheck"
        x.relation = "recheck"
        if root.scope:
            reads = [
                t.query.model_copy(update={"focus": None, "revise": None})
                for t in root.evidence
                if t.query and t.id in root.context.previous_sources
            ]
            if (
                not invalid
                and len(reads) > 1
                and not any(
                    getattr(o, key) is not None for key in (*FACETS, "period", "comparison")
                )
            ):
                o.remeasure = reads
            else:
                o.remeasure = [root.scope.model_copy(update={"focus": None, "revise": None})]
                if not o.period and not o.comparison:
                    o.comparison = root.objective.comparison
                o.inherit(root.scope, text)
            for key in ("metric", "component", "denominator", "grain"):
                if getattr(o, key) is None:
                    setattr(o, key, getattr(root.objective, key))
        return Route(
            o,
            Context(
                goals=root.context.goals,
                active=root.id,
                previous_transit=root.context.previous_transit,
                previous_housing=root.context.previous_housing,
                previous_rentals=root.context.previous_rentals,
                previous_studies=root.context.previous_studies,
                previous_profiles=root.context.previous_profiles,
            ),
            [],
            archive,
            root,
            correction=bool(invalid),
        )
    if o.persistence and active.scope and o.mode in {"continue", "recall"}:
        if not o.period and not o.comparison:
            o.period = window(active.scope)
            o.inherited.append("period")
        for k in ("boroughs", "districts", "exclude", "agencies"):
            if getattr(o, k) is None:
                setattr(o, k, getattr(active.scope, k))
                o.inherited.append(k)
        if active.scope.group_by[-1:] == ["category"] and not active.scope.categories:
            o.denominator = "all_categories"
    if (
        o.mode == "continue"
        and o.period
        and active.scope
        and not o.comparison
        and not o.persistence
    ):
        o.mode = "modify"
        x.relation = "modify"
    if (
        active.scope
        and o.mode in {"modify", "recall", "continue"}
        and not (o.period or o.comparison)
    ):
        # The calendar parser deliberately abstains on informal sub-year ranges.
        # Do not mistake that abstention for permission to inherit stale dates.
        years = set(temporal.years(text))
        if len(years) == 1 and (edit or display_request(text)):
            o.target_year = years.pop()
            x.relation = o.mode = "modify"
            o.compare_history = False
    if o.mode == "modify" and active.scope:
        if not o.period and not o.comparison and not o.target_year and active.objective.comparison:
            o.comparison = active.objective.comparison
            o.inherited.append("period")
        if (
            o.boroughs is not None
            and set(o.boroughs) != set(active.scope.boroughs)
            and not o.districts
        ):
            o.districts = []
        o.inherit(active.scope, text)
    ids = set(ctx.previous_sources)
    # Retrieve older versions only for an explicit before/after or denominator question.
    if re.search(
        r"排除前|原来|最初|前后|before (?:the )?exclusion|original|"
        r"previous (?:share|mix)",
        text,
        re.I,
    ):
        ids.update(e for mark in ctx.investigations[-2:] for e in mark.sources)
    retrieved = {t.id: t for p in chosen for t in p.evidence if t.id in ids}
    redraw = display_request(text)
    series = [t for t in retrieved.values() if t.id in ctx.previous_sources and t.query]
    if len(series) == 1 and o.mode in {"modify", "recall", "continue"}:
        last = next((v for v in ctx.views if v.source == series[0].id), None)
        if (
            not o.metric
            and last
            and (redraw or o.mode == "modify")
            and last.metric in {"daily", "closed_percent", "hours"}
        ):
            o.metric = last.metric
            o.inherited.append("metric")
    # A measured count remains available after a rate or duration projection.
    # Only reinterpret a stand-alone time series when its cohort still matches.
    count_projection = (
        o.metric == "count"
        and len(series) == 1
        and series[0].query.group_by in (["month"], ["quarter"], ["week"], ["day"])
        and any(
            v.source == series[0].id and v.metric in {"closed_percent", "hours", "daily"}
            for v in ctx.views
        )
    )
    projection = o.metric in {"daily", "closed_percent", "hours"} or count_projection
    changed = bool(
        active.scope
        and (
            (o.period and window(active.scope) != o.period)
            or (
                explicit
                and any(
                    getattr(o, k) is not None
                    and set(getattr(o, k)) != set(getattr(active.scope, k))
                    for k in FACETS
                )
            )
        )
    )
    if (
        active.scope
        and o.mode in {"recall", "continue", "modify"}
        and (redraw or projection or (changed and not o.comparison and not o.compare_history))
    ):
        # 'Same data, change the format' matches EDIT. Only restore actual published
        # rows when the joint selectors, grain and windows still match. A revised
        # scope stays scope-only, including when 'earlier' also matched compare_history.
        current = [t for t in retrieved.values() if t.id in ctx.previous_sources]
        # A measure may require extra source columns on the same cohort.
        missing = o.metric in {"closed_percent", "hours"} and any(
            not t.query.closure for t in series
        )
        if current and not missing and not o.target_year and not delivery_issue(o, current, []):
            x.relation = o.mode = "recall"
            retrieved = {t.id: t for t in current}
            if len(current) == 1:
                o.inherit(active.scope, text)
        else:
            x.relation = o.mode = "modify"
            o.compare_history = False
            o.inherit(active.scope, text)
    ctx.investigations = [
        mark for mark in ctx.investigations if set(mark.sources) <= retrieved.keys()
    ]
    return Route(o, ctx, list(retrieved.values()), archive, active)


def check_contrast(o: Objective, before: Dates, after: Dates, metric: str) -> None:
    if o.comparison and (o.comparison.before, o.comparison.after) != (before, after):
        raise InvalidAction(
            "Contrast must follow the required baseline → target order and exact periods."
        )
    if o.metric == "daily" and metric != "daily":
        raise InvalidAction("Contrast daily means rather than total counts.")
    if o.metric in {"share", "share_delta"} and metric != "share":
        raise InvalidAction(
            "Compare shares, not counts. The absolute difference is in percentage points."
        )
