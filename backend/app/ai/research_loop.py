"""Turn-local work and evidence ledger. Only closed labels and handles enter receipts."""

import re
from dataclasses import dataclass, field

from backend.app.ai.decisions import Context, Decision, Measure, PublicResults, Reply, Trace
from backend.app.ai.profiles import Profile
from backend.app.ai.workspace import Workspace

HINT = {
    "journey": "transit operation journey with both endpoints, not a stop search",
    "comparison_screen": "transit operation compare with criteria",
    "association": "use an aligned association operation, not independent inventories",
    "district_residual": "housing group_by:['district'], context_metric:ACS share key "
    "(no top, denominator or associate)",
    "housing_rate": "use housing or profiles with a housing_units denominator",
    "renter_rate": "use the same outcome with denominator:renter_occupied across boroughs",
    "linked_weather": "studies operation association with the original 311 cohort",
    "calculation": "use calculations on compatible inputs or rentals metric split",
}
ACTION = {
    "weather": "studies: use auto for a citywide station series. Grid requires boroughs, "
    "TAVG or PRCP and no stations. Use coverage to discover sites.",
    "association": "Use studies.operation=association for weather × 311, "
    "housing.associate for HPD × ACS, or profiles.associate for 311 × ACS. Preserve the outcome.",
    "demographics": "profiles: select valid metrics or use housing.context_metric at "
    "district level",
    "transit": "transit: restore the specific pending action with previous, patch only "
    "the changed endpoint or constraint.",
    "housing": "housing: retain the class, dates and conditions. Use "
    "group_by:['district'] without top for local comparisons.",
    "normalization": "Use a compatible denominator inside the outcome action, not a "
    "separate list of populations.",
}
RECOVER = {
    "invalid_parameters": "invalid_parameters",
    "unavailable": "no_observations",
    "unresolved_place": "geographic_identity",
    "ambiguous_place": "geographic_identity",
    "database_timeout": "temporary",
    "database_unavailable": "temporary",
    "unverified": "verification",
    "partial": "coverage",
    "invalid_schema": "invalid_parameters",
    "unreachable": "network",
}


def is_summary(message: str) -> bool:
    """Output preference only. No domain/operation is chosen here."""
    return bool(
        re.search(
            r"最终结论|一句话|两句话|简(?:单|短|要|洁).{0,4}(?:总结|结论)|只(?:需要|要|给).{0,6}结论|"
            r"\b(?:bottom line|(?:brief|final|short) (?:summary|conclusion)|"
            r"summari[sz]e (?:that|this|the findings)|in (?:one|two) sentences?)\b",
            message,
            re.I,
        )
    )


def saved_public(reply: Reply) -> PublicResults | None:
    # Retain only validated public aggregates in this in-memory, session-bound branch.
    # Do not preserve commercial outcomes or use them to decide what to restore.
    if (
        reply.rentals
        or reply.transit
        or reply.status not in {"success", "partial"}
        or not (reply.studies or reply.profiles or reply.housing)
    ):
        return None
    return PublicResults(studies=reply.studies, profiles=reply.profiles, housing=reply.housing)


def restore_public(ws: Workspace, prior: Context) -> bool:
    data = prior.public_results
    if not data or ws.studies or ws.housing or ws.profiles or ws.rentals or ws.transit:
        return False
    ws.studies = data.studies[:]
    ws.profiles = data.profiles[:]
    ws.housing = data.housing[:]
    for item in [*ws.studies, *ws.profiles, *ws.housing]:
        ws.seen.add(item.query.model_dump_json())
        ws.trace.evidence_reuse.append(item.id)
    ws.trace.record("public_evidence_restored", ids=ws.trace.evidence_reuse[:])
    return True


def measured(ws: Workspace | Reply) -> set[str]:
    found = set()
    if ws.calculations or any(r.query.metric == "split" for r in ws.rentals):
        found.add("calculation")
    for trip in ws.transit:
        if trip.query.operation == "journey" and trip.rows:
            found.add("journey")
        if trip.comparison is not None and trip.checked:
            found.add("comparison_screen")
    for study in ws.studies:
        if study.query.operation == "coverage":
            continue
        for row in study.rows:
            if (
                row.metrics.get("daily_mean") is not None
                or row.metrics.get("n")
                or any(k.startswith("month_") and v is not None for k, v in row.metrics.items())
            ):
                found.add(study.query.variable)
            if study.query.linked and row.lag is not None and row.metrics.get("n"):
                found.add("linked_weather")
    for result in [*ws.studies, *ws.profiles, *ws.housing]:
        if any(
            r.metrics.get("pearson") is not None or r.metrics.get("spearman") is not None
            for r in result.rows
        ):
            found.add("association")
    for h in ws.housing:
        for row in h.rows:
            if row.metrics.get("per_1000_units") is not None:
                found.add("housing_rate")
            if row.metrics.get("per_1000_renter") is not None:
                found.add("renter_rate")
            if row.district and row.metrics.get("residual") is not None:
                found.add("district_residual")
    for p in ws.profiles:
        if any(r.metrics.get("rate") is not None for r in p.rows):
            if p.query.denominator == "housing_units":
                found.add("housing_rate")
            if p.query.denominator == "renter_occupied":
                found.add("renter_rate")
    return found


def classify(status: str, error: str = "") -> str:
    if status == "invalid_parameters":
        if "coverage" in error.lower() or "complete dates" in error.lower():
            return "coverage"
        if "grid" in error.lower() or "combination" in error.lower():
            return "incompatible_parameters"
        if "reuse" in error.lower() or "repeat" in error.lower():
            return "duplicate"
    return RECOVER.get(status, status)


def inconsistent_drill(reply: Reply) -> bool:
    """Detect an unnamed change of subject between a ranked row and its breakdown."""
    cited = {ref.rsplit(".", 1)[0] for ref in reply.references}
    for axis, selector in (("category", "categories"), ("agency", "agencies")):
        for t in reply.evidence:
            parent = t.query
            if (
                not parent
                or parent.group_by != [axis]
                or parent.baseline
                or getattr(parent, selector)
            ):
                continue
            labels = [r.labels[0] for i, r in enumerate(t.rows, 1) if f"{t.id}.{i}" in cited]
            if len(labels) != 1:
                continue
            for other in reply.evidence:
                child = other.query
                if (
                    not child
                    or not child.group_by
                    or child.baseline
                    or not any(k.startswith(other.id + ".") for k in cited)
                ):
                    continue
                selected = getattr(child, selector)
                if (
                    len(selected) != 1
                    or selected == labels
                    or selected[0].casefold() in reply.answer.casefold()
                ):
                    continue
                if all(
                    getattr(parent, key) == getattr(child, key)
                    for key in (
                        "start",
                        "end_inclusive",
                        "boroughs",
                        "districts",
                        "categories",
                        "agencies",
                        "exclude",
                    )
                    if key != selector
                ):
                    return True
    return False


@dataclass
class Research:
    """Track essential outputs even if the planner forgets earlier commitments."""

    trace: Trace
    pending: set[Measure] = field(default_factory=set)
    failures: dict[str, dict[str, str]] = field(default_factory=dict)
    recoveries: set[tuple[str, str]] = field(default_factory=set)
    last_timeline: int = 0

    def observe(self, ws: Workspace) -> None:
        for event in self.trace.timeline[self.last_timeline :]:
            tool = event["tool"]
            operation = (
                "studies"
                if tool in {"summary", "association", "compare", "coverage", "sensitivity"}
                else tool
            )
            key = (
                operation + "." + ".".join(event.get("dimensions", [])[:2])
                if operation == "studies"
                else operation
            )
            status = event["status"]
            if status in {"complete", "empty", "partial"}:
                self.trace.record(
                    "evidence_acquired", tool=tool, source=event.get("evidence_id"), status=status
                )
                self.failures.pop(key, None)
            if status in RECOVER:
                kind = (
                    "network"
                    if event.get("access_issue")
                    else event.get("failure_class", classify(status))
                )
                self.failures[key] = {"operation": operation, "kind": kind}
                if operation == "studies":
                    self.failures[key]["variable"] = event["dimensions"][0]
                self.trace.record("tool_failure", tool=tool, kind=kind)
        self.last_timeline = len(self.trace.timeline)
        self.pending = set(self.trace.measures) - measured(ws)
        self.trace.unresolved_measures = sorted(self.pending)

    def compatible_rate(self, d: Decision, ws: Workspace) -> Decision | None:
        """Recover a rejected ACS projection from a single verified 311 numerator.

        Never relax a rejected selector. Rebuild from the delivered scope and
        the user's explicit unit, only when the planner already chose this join.
        """
        x = self.trace
        if not (
            d.answer
            and not d.clarify
            and "normalization" in x.objectives
            and d.blocked in {"missing_data", "unsupported", None}
            and any(
                e.get("action") == "profiles" and e["event"] == "action_rejected" for e in x.events
            )
            and not any(e["tool"] == "profiles" for e in x.timeline)
        ):
            return None
        if (
            ws.profiles
            or ws.housing
            or ws.rentals
            or ws.transit
            or ws.studies
            or ws.objective.places
            or ws.objective.districts
            or len(ws.tables) != 1
            or d.calculations
            or re.search(
                r"\bACS\b|survey|vintage|普查|调查版|不查|不用|without|instead of", ws.message, re.I
            )
        ):
            return None
        t = ws.tables[0]
        q = t.query
        if (
            not q
            or t.reused
            or t.coverage != "complete"
            or t.total is None
            or q.baseline
            or q.districts
            or len(q.boroughs) != 1
            or q.group_by not in ([], ["borough"])
            or q.closure
            or q.exclude
        ):
            return None
        units = re.findall(
            r"(?:per\s+(?:a\s+)?|每\s*)(thousand|千|万|[1-9][0-9,]*)\s*"
            r"(residents?|people|persons?|人|housing units?|套住房|"
            r"renter[- ]occupied units?|套租住住房)",
            ws.message,
            re.I,
        )
        if len(units) != 1:
            return None
        amount, base = units[0]
        scale = {"thousand": 1000, "千": 1000, "万": 10000}.get(amount.lower())
        if not scale:
            if not re.fullmatch(r"(?:\d{1,7}|\d{1,3}(?:,\d{3}){1,2})", amount):
                return None
            scale = int(amount.replace(",", ""))
        denominator = (
            "housing_units"
            if base.lower().startswith(("housing", "套住房"))
            else "renter_occupied"
            if base.lower().startswith(("renter", "套租住"))
            else "population"
        )
        try:
            profile = Profile(
                denominator=denominator,
                scale=scale,
                boroughs=q.boroughs,
                categories=q.categories,
                agencies=q.agencies,
                start=q.start,
                end_inclusive=q.end_inclusive,
            )
        except ValueError:
            return None
        x.record("scope_recovered", source=t.id, action="profiles", unit=denominator)
        return Decision(goals=["normalization"], profiles=[profile])

    def propose(self, d: Decision, ws: Workspace) -> None:
        x = self.trace
        # Only an operational proposal, explicit gap or initial commitment creates work.
        # A label attached to the final prose cannot retroactively change the analysis.
        requested = set(d.measures) if not d.answer or not x.tool_calls or d.missing else set()
        # Infer typed commitments from validated proposals. An initial inventory or
        # another source's correlation must not satisfy a requested linked read.
        if d.calculations:
            requested.add("calculation")
        for study in d.studies:
            if study.operation != "coverage":
                requested.add(study.variable)
            if study.linked:
                requested.add("linked_weather")
        for q in d.housing:
            if q.context_metric:
                requested.add("district_residual")
            elif q.associate and "association" in d.goals:
                requested.add("association")
            if q.denominator == "renter_occupied":
                requested.add("renter_rate")
            elif q.denominator == "housing_units":
                requested.add("housing_rate")
        if any(t.operation == "journey" for t in d.transit):
            requested.add("journey")
        x.measures = sorted(set(x.measures) | requested)
        self.pending = set(x.measures) - measured(ws)
        x.unresolved_measures = sorted(self.pending)
        actions = [
            name
            for name in (
                "queries",
                "profiles",
                "housing",
                "studies",
                "rentals",
                "transit",
                "search_places",
                "calculations",
                "contrasts",
            )
            if getattr(d, name)
        ]
        if actions:
            x.record(
                "replanned" if x.model_calls > 1 else "actions_proposed",
                actions=actions,
                cause="repair"
                if x.stage == "repair"
                else "observation"
                if x.model_calls > 1
                else "initial",
            )
        elif d.answer and not d.clarify:
            x.record("synthesis_proposed", outstanding=sorted(self.pending))

    def review(self, ws: Workspace, d: Decision, draft: Reply, feedback: list[str]) -> None:
        """Keep task obligations alive across drafts. No check on subjective advice."""
        x = self.trace
        self.observe(ws)
        if "ranking" in x.objectives and inconsistent_drill(draft):
            feedback.append(
                "The cited ranking and drill-down select different groups. "
                "Use focus on the cited parent row to measure its actual breakdown, "
                "or explicitly distinguish a different comparison."
            )
            draft.answer = ""
            x.record("scope_mismatch", kind="ranking")
        missing = set(x.unanswered)
        gaps = set(self.pending)
        if "comparison" in missing and ws.studies and not draft.references:
            refs = [
                f"[{t.id}.total]"
                for t in ws.objective.observations(ws.tables)
                if t.total is not None and t.query and not t.query.group_by
            ]
            if len(refs) == 2:
                feedback.append(
                    "Restore the original comparison. Cite both totals "
                    + " and ".join(refs)
                    + " in the answer together with the linked W measurements."
                )
        if not d.blocked:
            if d.calculations and ws.errors:
                feedback.extend(ws.errors)
            if draft.status == "unavailable" and not any(
                f["kind"] == "invalid_parameters" for f in self.failures.values()
            ):
                return
            # An attempted journey with resolved endpoints and a verified empty
            # network search is not a missing selection. No identical retry.
            if "journey" in gaps and any(
                t.query.operation == "journey" and not t.rows for t in ws.transit
            ):
                gaps.remove("journey")
                x.blocked = "network"
                missing.discard("transit")
            for measure in sorted(gaps):
                hint = HINT.get(measure, f"studies: variable {measure}, use method auto, grain day")
                feedback.append(f"Execute outstanding {measure}: {hint}.")
            for goal in sorted(missing & ACTION.keys()):
                if (
                    self.failures
                    or goal == "association"
                    or (goal == "normalization" and not x.scope_blocks)
                ):
                    feedback.append(ACTION[goal])
        if (gaps or d.blocked) and draft.status == "success":
            draft.status = "partial"
        if d.blocked or x.blocked != "network":
            x.blocked = d.blocked
        if d.blocked and not gaps and not missing:
            x.record("partial_limitation", kind=d.blocked)
        if feedback:
            x.record("synthesis_incomplete", goals=sorted(missing), measures=sorted(gaps))
        elif d.blocked:
            x.record("limitation_reported", kind=d.blocked)

    def recovery_credit(self) -> bool:
        """One correction opportunity per new failure family, never per parameter value."""
        kinds = {
            (f["operation"], f["kind"])
            for f in self.failures.values()
            if f["kind"] in {"invalid_parameters", "incompatible_parameters", "coverage"}
        }
        if self.trace.repeated_tools and self.trace.rounds[-1]["status"] == "actions":
            return False
        if kinds - self.recoveries:
            self.recoveries.update(kinds)
            return True
        return False
