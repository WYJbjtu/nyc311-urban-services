"""One cancellable, model-directed investigation. Repair actions, not whole paragraphs."""

import asyncio
import re
from collections.abc import Callable
from dataclasses import replace
from time import perf_counter
from typing import Protocol

from fastapi import HTTPException
from pydantic import ValidationError

from backend.app.ai import (
    completion,
    decision_checks,
    endpoints,
    research_loop,
    temporal,
    trip_resume,
)
from backend.app.ai.area_comparison import Criteria
from backend.app.ai.area_context import explain
from backend.app.ai.calculation import Calculation, Result
from backend.app.ai.continuity import (
    area_prompt,
    clarification,
    period_issue,
    relative_period,
    resume_issue,
    resumed_board,
    unresolved_board,
)
from backend.app.ai.contracts import Dates
from backend.app.ai.datasets import Study
from backend.app.ai.decisions import (
    Ask,
    Brief,
    Context,
    Decision,
    Draft,
    Language,
    Reply,
    Trace,
    View,
    investigate_further,
    language_mismatch,
    observations,
    public_question,
    response_language,
)
from backend.app.ai.decomposition import folds_case
from backend.app.ai.geography import extract, public_areas
from backend.app.ai.grounding import bind, fallback, obligations, scope, views
from backend.app.ai.housing import Housing
from backend.app.ai.interpret_results import interpret
from backend.app.ai.investigations import route
from backend.app.ai.meaning import (
    Objective,
    aligned_pair,
    delivery_issue,
    metric_issue,
    no_lookup,
    pair,
    supported_side,
    window,
)
from backend.app.ai.objectives import capacity, check_delivery, landmarks, suggestion
from backend.app.ai.place_tools import location_edit
from backend.app.ai.places import bare_place_followup
from backend.app.ai.presentation import display_request, display_requests
from backend.app.ai.privacy import recover
from backend.app.ai.profiles import Profile
from backend.app.ai.provider import ProviderError
from backend.app.ai.registry import Snapshot
from backend.app.ai.rental_scope import explicit_window
from backend.app.ai.rental_text import compose
from backend.app.ai.rentals import Rental
from backend.app.ai.resources import CURRENT, Meter, Policy, identifier, now
from backend.app.ai.semantic import Contrast, InvalidAction, Query, Table
from backend.app.ai.study_review import restore_transit_findings, review_studies, supported
from backend.app.ai.telemetry import milliseconds
from backend.app.ai.transit_tools import Transit, remember
from backend.app.ai.workspace import Conversations, Workspace, account, compact, dependencies

DISCUSSION = {"discussion", "coverage", "explanation"}
DB_FAILURES = {"database_timeout", "database_unavailable", "unverified"}


class AnalystModel(Protocol):
    model: str
    name: str

    async def decide(self, brief: Brief) -> dict: ...


class Analyst:
    def __init__(
        self,
        provider: AnalystModel | None,
        sink: Callable[[dict], None],
        *,
        policy: Policy,
        campaign_id: str,
    ) -> None:
        self.provider = provider
        self.sink = sink
        self.policy = policy
        self.campaign_id = campaign_id
        self.memory = Conversations()

    async def run(
        self,
        question: Ask,
        snapshot: Snapshot,
        *,
        session_id: str | None = None,
        conversation_id: str | None = None,
        emit: Callable[[str], None] = lambda _: None,
    ) -> Reply:
        session, conversation = session_id or identifier(), conversation_id or identifier()
        memory = self.memory.get(question.parent, session, conversation)
        message = recover(question.message.strip(), question.previous_blocked)
        select = getattr(self.provider, "for_question", None)
        provider = select(message, question.profile) if select else self.provider
        profile = question.profile or getattr(self.provider, "profile", None)
        x = Trace(
            run_id=identifier(),
            session_id=session,
            conversation_id=conversation,
            turn_id=identifier(),
            campaign_id=self.campaign_id,
            policy=self.policy.mode,
            started_at=now(),
            model=provider.model if provider else "off",
            reasoning=getattr(provider, "reasoning", None),
            provider=provider.name if provider else "off",
            profile=profile,
            routing="manual" if question.profile else "server default",
        )
        if profile == "adaptive":
            x.routing = (
                "adaptive: methodology or synthesis"
                if x.model == "deepseek-v4-pro"
                else "adaptive: routine"
            )
        meter = Meter(x, self.policy, perf_counter())
        language = response_language(
            message, question.language, memory.context.previous_language if memory else None
        )
        zh = language == "zh-CN"
        token = CURRENT.set(meter)
        status = "cancelled"
        x.record("task_established")
        try:
            if not public_question(message):
                status = "unsupported"
                return Reply(
                    status=status,
                    language=language,
                    execution=x,
                    parent=question.parent,
                    answer="请用公共地名提问，不要输入门牌、个人信息或代码。需要原始数值，可以展开已有回答的「数据与计算」下载公开汇总，不提供逐条记录。"
                    if zh
                    else "Use public place names, not private addresses, personal details or code. "
                    "For original values, open Sources & calculations under a result to download "
                    "the aggregates. Individual records aren't available.",
                )
            started = perf_counter()
            path = route(
                message,
                memory.archive if memory else (),
                memory.context if memory else Context(),
                x,
            )
            if question.choice and (
                not memory
                or not memory.context.pending
                or question.choice not in memory.context.pending_choices
            ):
                raise HTTPException(409, "choice_expired")
            if memory and (
                question.choice
                or (memory.context.pending and not path.reset_previous and not path.selected)
            ):
                path.context = memory.context
                path.ambiguous = False
                path.reset_previous = False
                path.evidence = memory.tables
            if (
                memory
                and research_loop.is_summary(message)
                and not any(
                    (
                        path.objective.boroughs,
                        path.objective.districts,
                        path.objective.categories,
                        path.objective.agencies,
                    )
                )
                and not path.reset_previous
                and not path.objective.period
                and not path.objective.comparison
                and (not path.selected or path.selected.id == memory.context.active)
            ):
                path.context = memory.context
                path.evidence = memory.tables
                path.ambiguous = False
                path.objective.mode = "recall"
            prior = path.context
            previous = path.source(memory.context if memory else Context())
            continuing = memory and not re.search(
                r"换个?话题|新话题|new topic|start over", message, re.I
            )
            places = await asyncio.to_thread(
                public_areas, message, previous.places if continuing else []
            )
            if (
                continuing
                and not places
                and len(previous.recent_places) == 2
                and re.search(
                    r"这两(?:个地方|处|地|个地点|个区域|个校区)|两地|两处|both places|these two|"
                    r"the two sites|between (?:the two|them)|which (?:of the two|of these places)",
                    message,
                    re.I,
                )
            ):
                places = previous.recent_places
            # A location-only change may need clarification before we know the new site.
            # Carry the prior public measurement, not a previous answer or user text.
            retaining = bool(
                continuing
                and (
                    previous.previous_housing
                    or previous.previous_rentals
                    or previous.previous_queries
                    or previous.previous_transit
                )
                and (
                    (previous.pending and previous.pending.slot == "area" and previous.retarget)
                    or re.search(
                        r"其他.*不变|保持.*条件|同样.*条件|保留.*(?:要求|预算|条件)|换到另|"
                        r"保持.*预算.*(?:换到|改到|换成|改成)|"
                        r"keep (?:my |the )?(?:previous |same )?(?:budget|criteria|requirements)|"
                        r"same (?:criteria|comparison|conditions)",
                        message,
                        re.I,
                    )
                )
            )
            # 'Change the previous place' is not a reference to its geography.
            if (
                retaining
                and places == previous.places
                and re.search(r"换|另|instead|another", message, re.I)
            ):
                places = []
            editing_place = bool(continuing and previous.places and location_edit(message))
            if editing_place and not places and not prior.places:
                prior = previous.model_copy(deep=True)
            retarget = bool(
                continuing
                and places
                and previous.places
                and (bare_place_followup(message) or retaining)
            )
            if retarget:
                # Only retain the analytical scopes. Old results must not be cited for a new point.
                path.evidence = []
                path.objective.boroughs = None
                path.objective.districts = None
                prior = Context(
                    places=previous.places,
                    goals=previous.goals,
                    retarget=True,
                    previous_queries=previous.previous_queries,
                    discussion_topics=previous.discussion_topics,
                )
            if (
                continuing
                and len(places) > 1
                and previous.places != places
                and path.evidence
                and path.objective.mode != "recheck"
            ):
                # Don't let just the last place's rows become the entire basis of
                # a new head-to-head decision. Fetch both in the same scope.
                path.evidence = []
                prior = Context(discussion_topics=previous.discussion_topics)
                path.objective.boroughs = list(extract(message).parents)
                path.objective.districts = None
            path.objective.locate(places)
            if continuing:
                prior = prior.model_copy(
                    update={
                        "past_observations": previous.past_observations,
                        "public_results": previous.public_results,
                        "previous_studies": previous.previous_studies,
                        "previous_profiles": previous.previous_profiles,
                        "previous_housing": previous.previous_housing,
                        "previous_rentals": previous.previous_rentals,
                        "previous_transit": previous.previous_transit,
                        "schedule": previous.schedule,
                        "previous_journey_routes": previous.previous_journey_routes,
                        **(
                            {
                                "retarget": True,
                                "goals": previous.goals,
                                "previous_queries": previous.previous_queries,
                                "discussion_topics": previous.discussion_topics,
                            }
                            if retaining
                            else {}
                        ),
                    }
                )
            if (
                prior.previous_transit
                and prior.previous_housing
                and (
                    re.search(
                        r"(?:不要|不再|去掉|移除|取消|不考虑|不用).{0,6}(?:住房维护|维修|HPD)|"
                        r"(?:drop|remove|ignore|without).{0,12}(?:maintenance|HPD)",
                        message,
                        re.I,
                    )
                    or (
                        re.search(r"只(?:比较|考虑|看)|\bonly\b", message, re.I)
                        and re.search(r"通勤|commut", message, re.I)
                        and not re.search(
                            r"维修|供暖|住房维护|HPD|noise|maintenance|heat|噪", message, re.I
                        )
                    )
                )
            ):
                prior = prior.model_copy(
                    update={
                        "previous_housing": [],
                        "goals": [g for g in prior.goals if g != "housing"],
                        "investigations": [
                            v.model_copy(update={"goals": [g for g in v.goals if g != "housing"]})
                            for v in prior.investigations
                        ],
                        "discussion_topics": [
                            topic
                            for topic in prior.discussion_topics
                            if topic
                            not in {"maintenance", "heat", "hot_water", "mold", "pests", "leaks"}
                        ],
                    }
                )
            x.resumed = bool(prior.pending)
            if prior.pending and prior.pending_objective:
                # Merge a slot patch with the validated task, never with the previous prose.
                previous_o = prior.pending_objective
                o = path.objective
                if not (o.period or o.comparison or o.target_year):
                    o.period, o.comparison = previous_o.period, previous_o.comparison
                for k in (
                    "categories",
                    "exclude",
                    "agencies",
                    "grain",
                    "metric",
                    "numerator",
                    "denominator",
                ):
                    if getattr(o, k) is None:
                        setattr(o, k, getattr(previous_o, k))
                if prior.pending.slot != "area" and not (
                    o.boroughs or o.districts or o.places or o.city_only
                ):
                    o.boroughs, o.districts, o.city_only = (
                        previous_o.boroughs,
                        previous_o.districts,
                        previous_o.city_only,
                    )
                    o.locate(previous_o.places)
                x.measures = prior.pending_measures[:]
            x.attempted_parent = bool(prior.failed_scopes)
            ws = Workspace(
                replace(memory, tables=path.evidence) if memory else None, snapshot, meter, emit
            )
            ws.objective = path.objective
            ws.message = message
            # On an implicit follow-up that has no lexical route, the model can
            # still identify the last public question. Offer selectors only,
            # never fabricated facts, a stale data handle, or the last answer.
            if (
                continuing
                and not ws.tables
                and not path.selected
                and not path.reset_previous
                and not prior.pending
                and not prior.retarget
                and not path.ambiguous
                and not no_lookup(message)
                and memory
            ):
                branch = next((p for p in memory.archive if p.id == previous.active), None)
                if branch and branch.status in {"success", "partial"} and branch.scope:
                    prior = prior.model_copy(update={"optional_scope": branch.scope})
            ws.prior = prior
            if continuing and prior.pending and prior.pending.slot == "area":
                ws.discovery.resume(prior.pending_places)
            if continuing:
                x.record(
                    "context_restored",
                    pending=prior.pending.slot if prior.pending else None,
                    ids=[t.id for t in ws.tables],
                )
            if prior.pending and prior.pending.slot == "area" and not no_lookup(message):
                if await trip_resume.resume(ws, question.choice):
                    x.purpose = "resume"
                    x.record("candidate_bound", role=prior.pending_role)
                elif question.choice and not prior.pending_role:
                    p = prior.pending_places[question.choice]
                    ws.objective.boroughs = []
                    ws.objective.locate([p])
                    ws.discovery.resume({question.choice: p})
                    x.purpose = "resume"
                    x.record("candidate_bound", role="area")
            if research_loop.is_summary(message) and path.objective.mode == "recall":
                research_loop.restore_public(ws, prior)
            x.context_ms = milliseconds(started)
            if path.ambiguous:
                reply = Reply(
                    status="clarify",
                    answer="你指的是之前哪项分析？请说一下地区、类别或时段。"
                    if zh
                    else "Which earlier analysis? A borough, category or period would help.",
                    pending=Draft(slot="goal"),
                    execution=x,
                )
            else:
                reply = await self.investigate(message, prior, ws, zh, provider, language)
            if (
                retaining
                and not ws.objective.places
                and not reply.pending
                and not (reply.rentals or reply.housing or reply.evidence)
                and x.failure == "no_progress"
            ):
                # An unresolved replacement is a recoverable slot, not a lost investigation.
                x.clarification_slot = "area"
                reply = Reply(
                    status="clarify",
                    execution=x,
                    pending=Draft(slot="area"),
                    answer=clarification("area", zh),
                )
            if reply.pending and reply.pending.slot == "area":
                await asyncio.to_thread(trip_resume.offer, ws, reply, zh)
            if path.correction:
                reply.answer = (
                    (
                        "更正：之前的结果与原问题的口径或证据不符，相关结论及其衍生比较已撤回。"
                        if zh
                        else "Correction: the earlier result did not match the requested scope "
                        "or evidence. I withdrew it and its dependent comparisons."
                    )
                    + "\n\n"
                    + reply.answer
                )
            reply.language = language
            places = ws.objective.places
            compose(reply, message, zh)
            restore_transit_findings(reply, zh, message)
            explain(reply, places, zh)
            calendar_notice(reply, ws.objective, zh)
            proof = completion.check(
                completion.named_goals(message, ws.objective), ws.objective, reply
            )
            proof.audit(reply)
            proof.disclose(reply, zh)
            finalize_comparisons(reply)
            selected = reply.evidence
            x.published_ids = [
                t.id
                for t in [
                    *selected,
                    *reply.studies,
                    *reply.profiles,
                    *reply.housing,
                    *reply.rentals,
                    *reply.transit,
                ]
            ]
            reply.visuals = primary_visuals(
                message, reply, pending_chart=prior.pending_chart, objective=ws.objective
            )
            if (
                reply.status in {"success", "partial"}
                and not no_visual(message)
                and (
                    len(display_requests(message)) > 1
                    or re.search(
                        r"图和表|表和图|table and (?:a )?(?:chart|graph)|chart and (?:a )?table",
                        message,
                        re.I,
                    )
                )
            ):
                reply.views = requested_views(
                    message, reply.evidence, reply.views, prior.views, ws.objective
                )
                reply.visuals = list(
                    dict.fromkeys([*(reply.visuals or []), *(v.source for v in reply.views)])
                )
            if not no_visual(message):
                kind = display_request(message)
                if kind in {"table", "bar", "line"}:
                    reply.artifact_kind = kind
                elif re.search("散点图|scatter", message, re.I):
                    reply.artifact_kind = "scatter"
                elif wants_chart(message) or prior.pending_chart:
                    reply.artifact_kind = "chart"
            if not research_loop.is_summary(message):
                interpret(reply, ws.objective, message, zh)
            else:
                reply.follow_up = None
            x.evidence_reuse.extend(t.id for t in selected if t.reused)
            if x.evidence_reuse and not ws.attempted:
                for key in ("dates", "place", "category"):
                    if getattr(x.basis, key) == "default":
                        setattr(x.basis, key, "inherited")
                x.date_source = x.basis.dates
            if reply.status in {"success", "partial"}:
                reply.supporting = [t for t in ws.tables if not t.reused and t not in selected]
                reply.calculations = [
                    c
                    for c in ws.calculations
                    if all(r.partition(".")[0] in x.published_ids for r in c.refs)
                ]
            started = perf_counter()
            older = (
                list(path.selected.evidence)
                if path.selected and path.objective.mode not in {"recheck", "cross"}
                else []
            )
            keep = (
                compact(selected, list({t.id: t for t in [*older, *ws.tables]}.values()))
                if x.failure != "unverified"
                else []
            )
            # Generated prose stays local. A scenario is not a database finding.
            recent = [p for p in previous.recent_places if p not in places] if continuing else []
            if reply.housing or reply.rentals or (reply.pending and reply.pending.slot == "area"):
                # Preserve only topic labels across geographic clarifications,
                # not prior user prose, provider text or private details.
                for topic, terms in {
                    "relocation": r"租|居住|搬家|\b(?:rent\w*|liv(?:e|ing)|lease|moving)\b",
                    "noise": r"噪|吵|\bnois\w*",
                    "maintenance": r"住房|维护|维修|违规|供暖|\b(?:maintenance|violations?|HPD)\b",
                    "heat": r"供暖|暖气|\bheat(?:ing)?\b",
                    "hot_water": r"热水|\bhot water\b",
                    "leaks": r"漏水|渗水|\bleak\w*\b",
                    "mold": r"霉|\bmou?ld\b",
                    "pests": r"虫|老鼠|\b(?:pests?|mice|rats?|roaches)\b",
                    "parking": r"停车|车位|\bparking\b",
                    "budget": r"预算|租金|实惠|\b(?:budget|afford\w*)\b",
                }.items():
                    if topic not in reply.topics and re.search(terms, message, re.I):
                        reply.topics.append(topic)
            pending_change = bool(
                reply.pending
                and reply.pending.slot == "area"
                and (retaining or prior.previous_transit and "transit" in x.objectives)
            )
            if pending_change:
                reply.topics = prior.discussion_topics[:]
            pending_market = bool(
                reply.pending
                and reply.pending.slot == "area"
                and "rentals" in x.objectives
                and not pending_change
            )
            window_hint = explicit_window(message) if pending_market else {}
            previous_actions = remember(
                [t.query for t in reply.transit],
                prior.previous_transit,
                ws.pending_transit if reply.pending else None,
                x.purpose != "new" or bool(reply.pending),
            )
            journey_routes = [
                r.routes for t in reply.transit if t.query.operation == "journey" for r in t.rows
            ]
            service_check = (
                bool(reply.transit)
                and all(t.query.operation in {"live", "history", "search"} for t in reply.transit)
                and any(t.operation == "compare" for t in previous_actions)
            )
            context = Context(
                pending_objective=ws.objective if reply.pending else None,
                pending_measures=x.measures if reply.pending else [],
                pending_role=ws.pending_role if reply.pending else None,
                pending_choices=list(reply.choices),
                public_results=research_loop.saved_public(reply)
                or (prior.public_results if reply.pending else None),
                pending_rental_window=Rental(**window_hint) if window_hint else None,
                pending_chart=pending_market and wants_chart(message) and not no_visual(message),
                retarget=pending_change,
                places=places or (previous.places if x.purpose == "discuss" and continuing else []),
                pending_places=ws.discovery.candidates
                if reply.pending and reply.pending.slot == "area"
                else {},
                recent_places=(recent + places)[-2:] if places or x.purpose == "discuss" else [],
                previous_queries=[t.query for t in selected if t.query]
                if places
                else (prior.previous_queries if x.purpose == "discuss" or pending_change else []),
                previous_transit=previous_actions,
                pending_trip_limits=endpoints.pending_limits(message, prior.pending_trip_limits)
                if reply.pending and reply.pending.slot == "area" and "transit" in x.objectives
                else None,
                pending_trip_hints=endpoints.pending_hints(message) or prior.pending_trip_hints
                if reply.pending
                and reply.pending.slot == "area"
                and "transit" in x.objectives
                and not ws.pending_transit
                else [],
                schedule=next(
                    (
                        (t.query, t.plan)
                        for t in reply.transit
                        if t.comparison is not None and t.plan is not None
                    ),
                    prior.schedule if any(t.criteria for t in previous_actions) else None,
                ),
                previous_journey_routes=journey_routes
                or (
                    prior.previous_journey_routes
                    if any(t.operation == "journey" for t in previous_actions)
                    and not any(t.query.operation == "journey" for t in reply.transit)
                    else []
                ),
                previous_rentals=[r.query for r in reply.rentals]
                or (
                    prior.previous_rentals
                    if x.purpose == "discuss" or pending_change or reply.transit
                    else []
                ),
                previous_housing=[h.query for h in reply.housing]
                or (
                    prior.previous_housing
                    if x.purpose == "discuss" or pending_change or service_check
                    else []
                ),
                previous_profiles=[s.query for s in reply.profiles]
                or (prior.previous_profiles if x.purpose == "discuss" or pending_change else []),
                past_observations=observations(reply) if not places else [],
                previous_studies=[s.query for s in reply.studies]
                or (prior.previous_studies if x.purpose == "discuss" or pending_change else []),
                goals=prior.goals if pending_change else x.objectives,
                investigations=landmarks(prior, reply, keep),
                discussion_topics=reply.topics
                or (prior.discussion_topics if x.purpose == "discuss" or prior.retarget else []),
                assumptions=[c for c in reply.calculations if not c.refs][-4:]
                if not selected
                else [],
                unfinished=x.unanswered,
                pending=reply.pending or (prior.pending if x.failure and not selected else None),
                basis=x.basis,
                previous_sources=x.published_ids or prior.previous_sources,
                previous_language="zh" if zh else "en",
                views=reply.views or ([] if selected else prior.views),
                cited_cells=reply.references[-32:] or ([] if selected else prior.cited_cells),
                failed_scopes=ws.attempted[-2:]
                if x.failure and not selected and x.failure != "no_progress"
                else [],
                failed_without_scope=bool(
                    x.failure
                    and not reply.pending
                    and not ws.attempted
                    and not (
                        reply.transit
                        or reply.rentals
                        or reply.profiles
                        or reply.studies
                        or reply.housing
                    )
                    and not set(x.objectives) <= DISCUSSION
                ),
                active=prior.active if x.purpose == "discuss" else x.investigation,
            )
            if reply.pending:
                x.record(
                    "clarification_requested", slot=reply.pending.slot, options=len(reply.choices)
                )
            else:
                if x.resumed and any(t["status"] == "complete" for t in x.timeline):
                    x.record("task_resumed", slot=prior.pending.slot)
                if x.completed:
                    x.record("objectives_addressed", goals=x.completed, ids=x.published_ids)
                x.record(
                    "synthesis_delivered",
                    source="fallback" if x.fallback else "validated",
                    status=reply.status,
                )
                if reply.visuals:
                    x.record("artifacts_selected", ids=reply.visuals)
            x.attempted_retained = bool(context.failed_scopes)
            archive = path.save(reply, context, keep)
            self.memory.save(reply, context, keep, message, ws.sequence, archive)
            x.context_ms += milliseconds(started)
            status = reply.status
            return reply
        except asyncio.CancelledError:
            x.failure = "cancelled"
            raise
        finally:
            CURRENT.reset(token)
            account(meter, status)
            x.record(
                "terminated",
                reason=x.termination,
                status=status,
                open=x.unanswered,
                measures=x.unresolved_measures,
            )
            self.sink({**x.model_dump(), "status": status})

    async def decide(self, brief: Brief, ws: Workspace, provider: AnalystModel | None) -> Decision:
        x = ws.trace
        x.model_calls += 1
        ws.meter.check("rounds", x.model_calls)
        x.stage = (
            "repair"
            if brief.feedback
            else "review_evidence"
            if ws.attempted
            or ws.calculations
            or ws.studies
            or ws.profiles
            or ws.housing
            or ws.rentals
            or ws.transit
            or brief.search_results
            else "followup"
            if brief.context.goals
            else "initial"
        )
        ws.emit(x.stage)
        step = {
            "stage": x.stage,
            "model": x.model,
            "reasoning": x.reasoning,
            "round": x.model_calls,
            "offset_ms": ws.meter.elapsed(),
            "status": "interrupted",
            "objectives": brief.objectives,
            "still_needed": brief.still_needed,
            "available": [
                t.id
                for t in [
                    *ws.objective.observations(brief.evidence),
                    *brief.study_results,
                    *brief.profile_results,
                    *brief.housing_results,
                    *brief.rental_results,
                    *brief.transit_results,
                ]
            ],
        }
        x.rounds.append(step)
        before = perf_counter()
        try:
            if not provider:
                raise ProviderError
            raw = action_envelope(await provider.decide(brief))
            # Only typed envelope names and dispositions belong in diagnostics. No model
            # prose, arguments, private comparisons, commercial outcomes or raw IDs.
            step["fields"] = sorted(set(raw).intersection(Decision.model_fields))
            if not raw.get("goals"):
                raw = {**raw, "goals": brief.objectives or suggested_goals(brief, raw)}
            # A bad calculation must not discard an independent finding or shift later C slots.
            if raw.get("answer") and isinstance(raw.get("calculations"), list):
                for i, calc in enumerate(raw["calculations"]):
                    try:
                        Calculation.model_validate(calc)
                    except ValidationError as exc:
                        step["issues"] = schema_hints(exc)
                        raw = {**raw, "calculations": raw["calculations"][:i]}
                        break
            # Retain valid independent reads. Never echo invalid arguments or unknown keys.
            valid = {
                "queries": [],
                "contrasts": [],
                "studies": [],
                "profiles": [],
                "housing": [],
                "rentals": [],
                "transit": [],
            }
            issues = []
            for name, kind in (
                ("queries", Query),
                ("contrasts", Contrast),
                ("studies", Study),
                ("profiles", Profile),
                ("housing", Housing),
                ("rentals", Rental),
                ("transit", Transit),
            ):
                if isinstance(raw.get(name), list):
                    for item in raw[name]:
                        try:
                            if isinstance(item, dict):
                                item = normalize_action(kind, item)
                            if kind in {Study, Profile, Housing, Rental, Transit} and isinstance(
                                item, dict
                            ):
                                # Presentation is local, not part of data selection. Some models
                                # copy these UI/requirement hints into otherwise valid actions.
                                item = {
                                    k: v
                                    for k, v in item.items()
                                    if k
                                    not in {
                                        "chart",
                                        "charts",
                                        "view",
                                        "views",
                                        "visuals",
                                        "visualize",
                                        "plot",
                                    }
                                }
                                if brief.requirements and brief.requirements.city_only:
                                    item.pop("city_only", None)
                                if (
                                    kind is Study
                                    and item.get("operation") == "summary"
                                    and item.get("variable", "TAVG") in ("TAVG", "PRCP")
                                    and item.get("grain") == "month"
                                ):
                                    # Monthly summaries are projected from complete daily bins.
                                    item["grain"] = "day"
                            if (
                                kind is Profile
                                and isinstance(item, dict)
                                and item.get("districts")
                                and item.get("metrics")
                                and item.get("denominator")
                                in ("occupied", "housing_units", "population")
                            ):
                                # Keep independently requested ACS cells when an accompanying
                                # district rate is invalid. Never calculate that rate, or pass
                                # off the contextual estimate as normalized evidence.
                                item = {
                                    k: v
                                    for k, v in item.items()
                                    if k
                                    not in {
                                        "denominator",
                                        "categories",
                                        "exclude",
                                        "agencies",
                                        "associate",
                                        "scale",
                                        "exposure",
                                    }
                                }
                                issues.append(
                                    "District rate rejected. Report CDTA estimates separately; "
                                    "use a separate profile with explicit boroughs and no "
                                    "districts for a compatible broader rate."
                                )
                                x.scope_blocks += 1
                            if (
                                kind is Query
                                and isinstance(item, dict)
                                and isinstance(item.get("baseline"), dict)
                                and isinstance(item.get("group_by"), list)
                                and any(
                                    k in {"day", "week", "month", "quarter"}
                                    for k in item["group_by"]
                                    if isinstance(k, str)
                                )
                                and not (item.get("focus") or item.get("revise"))
                            ):
                                # Paired time series use independent time buckets, never
                                # align by absolute date or fabricate missing observations.
                                spec = {
                                    k: v
                                    for k, v in item.items()
                                    if k not in {"baseline", "order", "leaders"}
                                }
                                windows = [
                                    Query.model_validate(
                                        {
                                            **spec,
                                            **Dates.model_validate(item["baseline"]).model_dump(),
                                        }
                                    ),
                                    Query.model_validate(spec),
                                ]
                                valid[name].extend(windows)
                                x.scope_repairs.append(["paired_time_windows"])
                                continue
                            if kind is Query:
                                aligned = aligned_pair(item, brief.requirements, brief.objectives)
                                if aligned != item:
                                    x.scope_repairs.append(["align_periods"])
                                    item = aligned
                            valid[name].append(kind.model_validate(item))
                        except ValidationError as exc:
                            issues.extend(f"{name}: {hint}" for hint in schema_hints(exc))
                            if any(
                                err["type"] == "extra_forbidden"
                                for err in exc.errors(include_input=False)
                            ):
                                issues.append(
                                    f"{name}: allowed fields only: "
                                    + ", ".join(
                                        k for k, v in kind.model_fields.items() if not v.exclude
                                    )
                                )
                            x.record("action_rejected", action=name, kind="invalid_parameters")
            if issues and not any(valid.values()):
                step["issues"] = sorted(set(issues))
            if any(valid.values()):
                # Some planners echo a completed action alongside their final answer.
                # Decision.from_wire rightly discards answers accompanying *new* reads.
                # Recognize exact same-turn matches first; never throw away the draft
                # or re-run a private join just because it was echoed.
                if not issues and raw.get("answer") and not raw.get("search_places"):
                    echoes = completed_reads(valid, brief)
                    if echoes:
                        step["echoed"] = echoes
                        x.reused_tools += len(echoes)
                        valid = {name: [] for name in valid}
                raw = {**raw, **valid}
                if issues:
                    step["issues"] = sorted(set(issues))
            decision = Decision.from_wire(raw)
            step.update(
                status="answer" if decision.answer or decision.clarify else "actions",
                proposed=len(decision.search_places)
                + len(decision.queries)
                + len(decision.studies)
                + len(decision.profiles)
                + len(decision.housing)
                + len(decision.rentals)
                + len(decision.transit)
                + len(decision.contrasts)
                + len(decision.calculations),
            )
            return decision
        except ValidationError as exc:
            step.update(status="invalid_schema", issues=step.get("issues") or schema_hints(exc))
            raise
        except ProviderError as exc:
            step["status"] = exc.category
            raise
        finally:
            step["duration_ms"] = milliseconds(before)
            x.model_ms += step["duration_ms"]

    async def investigate(
        self,
        message: str,
        prior: Context,
        ws: Workspace,
        zh: bool,
        provider: AnalystModel | None,
        language: Language | None = None,
    ) -> Reply:
        x, meter, o = ws.trace, ws.meter, ws.objective
        local_only = no_lookup(message)
        restored = bool(o.mode == "recall" and ws.tables and display_request(message))
        goals = {"discussion"} if local_only and not restored else obligations(message)
        if not local_only and o.metric in {"hours", "closed_percent"}:
            goals.add("closure")
        if restored:
            x.purpose = "resume"
        if not local_only and o.metric == "contribution" and o.comparison:
            goals.add("drivers")
        if prior.retarget:
            goals.update(set(prior.goals) - DISCUSSION)
            if prior.previous_housing:
                goals.add("housing")
            if prior.previous_rentals:
                goals.add("rentals")
        if prior.pending and x.purpose == "resume":
            goals.update(set(prior.goals) - DISCUSSION)
            if ws.transit:
                goals.add("transit")
        x.obligations = sorted(goals)
        board = resumed_board(message, prior)
        ambiguous = unresolved_board(message, prior, ws.tables)
        relative = relative_period(message, prior, ws.tables)
        if o.mode == "cross" and re.search("分母|denominator|概念|区别|直接比较", message, re.I):
            goals = {"discussion"}
        if o.mode == "recheck":
            goals.update(set(prior.goals) - DISCUSSION - {"discovery"})
            x.purpose = "deepen"
        if relative and re.search(
            r"compare|change|difference|vs|环比|比较|相差|变化", message, re.I
        ):
            anchor = next(
                (window(t.query) for t in ws.tables if t.id in prior.previous_sources and t.query),
                None,
            )
            if anchor:
                o.comparison = pair(*sorted((relative, anchor), key=lambda a: a.start))
        if relative and not o.comparison:
            o.period = ws.relative_only = relative
        carry = prior.investigations and (
            o.metric in {None, "count"}
            or re.search("same measure|保持指标|同一指标", message, re.I)
        )
        if o.metric == "count" and any(
            v.metric in {"closed_percent", "hours", "daily"} for v in prior.views
        ):
            carry = False
        if o.mode == "modify" and carry:
            goals.update(
                set(prior.investigations[-1].goals) - DISCUSSION - {"discovery", "exclusion"}
            )
        feedback = []
        screens = [
            (i, t)
            for i, t in enumerate(prior.previous_transit, 1)
            if t.operation == "compare" and t.criteria and t.criteria.rent
        ]
        if len(screens) == 1 and not local_only:
            index, screen = screens[0]
            try:
                amount = decision_checks.budget_edit(message, screen.criteria.budget)
            except InvalidAction:
                return Reply(
                    status="clarify",
                    pending=Draft(slot="goal"),
                    execution=x,
                    answer="请确认新的每月租金上限和分摊方式。"
                    if zh
                    else "What monthly rent limit and split should I use?",
                )
            if amount:
                feedback = [
                    (
                        f"Edit transit previous {index}, criteria.budget={amount} "
                        f"({screen.criteria.budget_basis}, calculated locally from "
                        f"user's change). Preserve all unrelated settings. Run the "
                        f"comparison."
                    )
                ]
        if board:
            o.districts = [board]
            goals.update(prior.goals)
            feedback = [f"Resolved reported district {board}. Resume pending objectives."]
        required = completion.named_goals(message, o)
        goals.update(required)
        stalled = 0
        facts = set()
        recovery = None
        best = None
        discovery = ws.discovery
        selected_places = bool(ws.transit or (prior.pending and o.places and x.purpose == "resume"))
        work = research_loop.Research(x)
        if ws.errors:
            feedback.extend(ws.errors)
        while True:
            work.observe(ws)
            if stalled >= 2 and work.recovery_credit():
                stalled = 1
            if stalled >= 2:
                x.record("stagnation", kind=x.rounds[-1]["status"])
                x.termination = x.failure = "no_progress"
                break
            x.objectives = sorted(goals)
            needed = (
                goals
                - capacity(o.observations(ws.tables), x)
                - supported(
                    ws.studies, ws.profiles, ws.housing, ws.rentals, ws.transit, question=ws.message
                )
            )
            if o.places and any(not t.reused for t in ws.tables):
                needed.discard("geography")
            proof = completion.check(required, o, ws)
            needed.update(proof.gaps)
            brief = Brief(
                language=language,
                question=message,
                context=prior,
                requirements=o,
                objectives=x.objectives,
                purpose=x.purpose,
                resolved_relative_period=relative,
                synthesis_requested=bool(
                    stalled
                    and x.repeated_tools
                    and not needed
                    and not work.pending
                    and not period_issue(relative, ws.tables)
                ),
                outstanding=sorted(work.pending),
                failures=list(work.failures.values()),
                still_needed=sorted(needed),
                open_measures=proof.hints(),
                evidence=ws.tables[-16:],
                study_results=ws.studies[:],
                profile_results=ws.profiles[:],
                housing_results=ws.housing[:],
                rental_results=ws.rentals[:],
                transit_results=ws.transit[:],
                calculations=ws.calculations[:],
                feedback=feedback,
                candidates=discovery.candidates.copy(),
                search_results=discovery.results[:],
            )
            if x.profile == "adaptive" and (advance := getattr(provider, "next_step", None)):
                provider = advance(brief)
            try:
                decision = await self.decide(brief, ws, provider)
            except ProviderError as exc:
                x.failure = exc.category
                meter.failure(exc.category)
                break
            except ValidationError:
                x.record("proposal_rejected", kind="invalid_parameters")
                feedback = ["Correct these schema issues:", *x.rounds[-1]["issues"]]
                stalled += 1
            else:
                ws.errors.clear()
                if repair := work.compatible_rate(decision, ws):
                    decision = repair
                work.propose(decision, ws)
                if decision.reuse_public and not (decision.answer or x.rounds[-1]["proposed"]):
                    if research_loop.restore_public(ws, prior):
                        stalled = 0
                        feedback = ["Use the restored observations for the requested synthesis."]
                    else:
                        stalled += 1
                        feedback = ["No more to restore. Use results or request a new read."]
                    continue
                if (
                    prior.pending
                    and ws.transit
                    and decision.clarify
                    and all(t.query.operation in {"journey", "compare"} for t in ws.transit)
                ):
                    feedback = ["Endpoint bound. Give the trip or network limitation."]
                    stalled += 1
                    continue
                if (
                    o.mode in {"recall", "modify"}
                    and o.metric in {"count", "daily", "share"}
                    and "closure" not in x.obligations
                    and "closure" not in required
                    and not re.search(
                        "结案|关闭率|时长|clos(?:ure|ed|ing)|time to close", message, re.I
                    )
                    and any(v.metric in {"hours", "closed_percent"} for v in prior.views)
                ):
                    decision.goals = [goal for goal in decision.goals if goal != "closure"] or [
                        "volume"
                    ]
                    decision.missing = [goal for goal in decision.missing if goal != "closure"]
                if decision.clarify and decision.clarify.slot == "area" and not ws.transit:
                    parents = extract(message).parents
                    matches = [
                        p
                        for p in discovery.candidates.values()
                        if len(parents) == 1
                        and p.borough in parents
                        and not p.note.startswith("Partial name")
                    ]
                    if (
                        len(matches) == 1
                        and re.search(r"校区|campus", message, re.I)
                        and not stalled
                    ):
                        feedback = [
                            (
                                "The stated borough resolves a unique campus candidate. Use "
                                "that destination now unless another endpoint is missing."
                            )
                        ]
                        stalled += 1
                        continue
                if (
                    (decision.answer or decision.clarify)
                    and (
                        not decision.clarify
                        or (
                            (ws.tables or prior.past_observations)
                            and not stalled
                            and decision.clarify.slot != "area"
                        )
                    )
                    and not local_only
                    and not decision.calculations
                    and (investigate_further(message) or decision.purpose == "deepen")
                    and not (
                        ws.calculations
                        or ws.profiles
                        or ws.studies
                        or ws.housing
                        or ws.transit
                        or ws.rentals
                        or any(not t.reused for t in ws.tables)
                    )
                ):
                    feedback = [
                        (
                            "No new measurement yet. Execute a new supported read, "
                            "contrast or calculation on compatible evidence before "
                            "concluding."
                        )
                    ]
                    stalled += 1
                    continue
                if (
                    not local_only
                    and not ws.attempted
                    and not ws.transit
                    and not ws.housing
                    and not ws.profiles
                    and not ws.studies
                    and not ws.rentals
                ):
                    decision = resolve_redraw(decision, ws, stalled)
                if decision.search_places and not local_only:
                    if not discovery.results and not brief.evidence:
                        goals.update(set(decision.goals) - {"geography", "discovery"})
                    if decision.topics:
                        topics = decision.topics
                        if prior.retarget:
                            topics = list(dict.fromkeys([*prior.discussion_topics, *topics]))
                        prior = prior.model_copy(update={"discussion_topics": topics})
                    ws.emit("places")
                    if not discovery.results:
                        for p in o.places:
                            discovery.add(p)
                    changed = await discovery.lookup(decision.search_places, meter)
                    meter.check("tools", x.tool_calls)
                    feedback = []
                    if not changed:
                        stalled += 1
                        feedback = [
                            "No new matches. Try another public name, ask a specific "
                            "question or give conditional advice."
                        ]
                    else:
                        stalled = 0
                    continue
                reads = (
                    decision.queries
                    or decision.studies
                    or decision.profiles
                    or decision.housing
                    or decision.rentals
                    or decision.transit
                )
                if (decision.use_places and not (selected_places and ws.transit)) or (
                    (discovery.results or discovery.candidates)
                    and reads
                    and not selected_places
                    and not (
                        decision.transit
                        and not decision.use_places
                        and all(t.operation in {"journey", "compare"} for t in decision.transit)
                    )
                ):
                    resolved = discovery.resolve(decision.use_places)
                    stated = extract(message).parents
                    if (
                        not resolved
                        or (
                            len(stated) == len(resolved) == 1
                            and resolved[0].borough not in stated
                            and not (o.compare_history or "comparison" in decision.goals)
                        )
                        or (
                            resolved != o.places
                            and (
                                ws.attempted
                                or ws.studies
                                or ws.profiles
                                or ws.housing
                                or ws.rentals
                            )
                        )
                    ):
                        feedback = [
                            "Select matching candidates with use_places alongside your actions. "
                            "Do not change an already measured geography, guess or substitute. "
                            "If unclear, ask which site or street section with clarify.slot=area."
                        ]
                        stalled += 1
                        continue
                    if not selected_places:
                        if prior.places and resolved != prior.places and location_edit(message):
                            prior = prior.model_copy(update={"retarget": True})
                            ws.prior = prior
                            goals.update(set(prior.goals) - DISCUSSION)
                        if resolved != prior.places and not o.compare_history:
                            ws.tables.clear()
                            ws.seen.clear()
                        o.boroughs = list(stated)
                        o.locate(resolved)
                        selected_places = True
                        decision.basis.place = "explicit"
                        x.basis.place = "explicit"
                        if not (reads or decision.answer or decision.clarify):
                            feedback = ["Place selected. Now investigate requirements.places."]
                            stalled = 0
                            continue
                    elif not (reads or decision.answer or decision.clarify):
                        feedback = [
                            "Place selected. Use queries, housing, rentals, profiles or studies."
                        ]
                        stalled += 1
                        continue
                if (
                    prior.retarget
                    and not o.places
                    and prior.previous_rentals
                    and not discovery.candidates
                    and not decision.clarify
                    and not o.boroughs
                    and not o.districts
                    and not any(q.zips for q in decision.rentals)
                    and not (decision.transit or ws.transit)
                ):
                    # No new location: do not render an implicit city benchmark in place
                    # of the target. Searches and candidate selection run above.
                    decision = Decision(goals=["rentals"], clarify=Draft(slot="area"))
                if ambiguous and not o.places:
                    decision = area_prompt(message, ambiguous, decision, zh)
                    decision.basis.place = "unresolved"
                if decision.clarify and not decision.answer:
                    decision.answer = clarification(decision.clarify.slot, zh)
                if "purpose" in decision.model_fields_set and (
                    not ws.attempted or decision.purpose != "new"
                ):
                    x.purpose = decision.purpose
                if restored and not reads:
                    x.purpose = "resume"
                elif o.mode == "modify" or any(q.revise for q in decision.queries):
                    x.purpose = "revise"
                if board or prior.pending and (decision.continuation or selected_places):
                    x.purpose = "resume"
                    goals.update(prior.goals)
                elif x.purpose == "revise" and carry:
                    goals.update(
                        set(prior.investigations[-1].goals)
                        - DISCUSSION
                        - {"discovery", "exclusion"}
                    )
                elif (
                    decision.answer
                    and not (
                        ws.attempted
                        or ws.profiles
                        or ws.studies
                        or ws.housing
                        or ws.rentals
                        or ws.transit
                    )
                    and set(decision.goals) <= DISCUSSION
                ):
                    x.purpose = "discuss"
                if (
                    decision.continuation
                    and prior.failed_without_scope
                    and not decision.clarify
                    and not (prior.previous_transit and any(t.previous for t in decision.transit))
                ):
                    x.clarification_slot = "goal"
                    x.unanswered = prior.goals or decision.goals
                    return Reply(
                        status="clarify",
                        execution=x,
                        pending=Draft(slot="goal"),
                        answer="上次未能确认分析范围。你想沿用哪个地区和时段？"
                        if zh
                        else "I couldn't verify the earlier scope. Which place and period?",
                    )
                goals.update(decision.goals)
                if restored and display_request(message) != "text":
                    goals.add("volume")
                if decision.answer:
                    reconcile_screen(goals, ws)
                    # A standalone local screen is already complete. A model cannot
                    # inspect or rank its commercial rows. Avoid an ungrounded synthesis
                    # and keep every branch independent of commercial availability.
                    if (
                        len(ws.transit) == 1
                        and ws.transit[0].comparison is not None
                        and (criteria := ws.transit[0].query.criteria)
                        and criteria.rent
                        and not (
                            ws.errors
                            or ws.tables
                            or ws.studies
                            or ws.housing
                            or ws.rentals
                            or ws.profiles
                            or ws.calculations
                        )
                        and goals
                        <= screen_goals(criteria)
                        | DISCUSSION
                        | {"geography", "ranking", "time", "discovery"}
                        and not ws.transit[0].query.reliability
                        and not decision.clarify
                    ):
                        x.completed = sorted(goals)
                        x.grounded = True
                        x.validated = True
                        x.explanation_source = "renderer"
                        x.unanswered = []
                        return Reply(
                            status="success",
                            answer="本地筛选已完成。" if zh else "Local comparison complete.",
                            execution=x,
                            transit=ws.transit,
                            visuals=[ws.transit[0].id],
                            topics=decision.topics,
                        )
                    if (
                        ws.profiles
                        and any(p.baseline_id for p in ws.profiles)
                        and "drivers" not in x.obligations
                        and "drivers" not in decision.goals
                        and o.metric != "contribution"
                        and "normalization" in goals
                    ):
                        # A rate revision can keep a prior cohort without asking for another
                        # contribution-to-net decomposition. Never drop an explicit objective.
                        goals.discard("drivers")
                if local_only and reads:
                    decision.queries = []
                    decision.studies = []
                    decision.profiles = []
                    decision.housing = []
                    decision.transit = []
                    decision.rentals = [q for q in decision.rentals if q.metric == "split"]
                    if not decision.rentals:
                        ws.errors = ["No database lookup. Answer with existing inputs only."]
                if (
                    not restored
                    and not ws.attempted
                    and not decision.queries
                    and not decision.studies
                    and not decision.profiles
                    and not decision.housing
                    and not decision.rentals
                    and not decision.transit
                    and not ws.transit
                    and not ws.rentals
                    and not ws.studies
                    and not ws.profiles
                    and not ws.housing
                    and (
                        local_only
                        or (
                            x.purpose == "discuss"
                            and not (o.period or o.comparison or board or o.mode == "recheck")
                            and not (goals & {"volume", "drivers", "discovery"})
                        )
                    )
                ):
                    goals = set(decision.goals) & DISCUSSION or {"discussion"}
                    x.purpose = "discuss"
                if "basis" in decision.model_fields_set or not ws.attempted:
                    x.basis = decision.basis
                for key, field in [
                    ("dates", "period"),
                    ("category", "categories"),
                    ("place", "boroughs"),
                ]:
                    if field in o.inherited:
                        setattr(x.basis, key, "inherited")
                x.objectives = sorted(goals)
                x.date_source = x.basis.dates
                prior_count = len(ws.calculations)
                if decision.answer:
                    if decision.calculations:
                        ws.compute(decision.calculations)
                        meter.check("tools", x.tool_calls)
                    ws.emit("validate")
                    start = perf_counter()
                    if ws.studies or ws.profiles or ws.housing or ws.rentals or ws.transit:
                        draft, feedback = review_studies(
                            decision,
                            x,
                            ws.studies,
                            ws.tables,
                            no_visual(message),
                            zh,
                            profiles=ws.profiles,
                            housing=ws.housing,
                            rentals=ws.rentals,
                            transit=ws.transit,
                            question=message,
                            places=o.places,
                            calculations=ws.calculations,
                        )
                        if prior.retarget:
                            missing = {s.variable for s in prior.previous_studies} - {
                                r.query.variable for r in ws.studies
                            }
                            if missing:
                                feedback.append(
                                    "Repeat prior variables for the new place: "
                                    + ", ".join(sorted(missing))
                                )
                    else:
                        draft, feedback = review(
                            message,
                            decision,
                            ws.tables,
                            x,
                            zh,
                            relative,
                            o,
                            calculations=ws.calculations,
                            previous_views=prior.views,
                        )
                        if (
                            o.places
                            and not local_only
                            and not draft.evidence
                            and not (
                                draft.pending
                                and (
                                    discovery.results
                                    or any(p.kind in {"street", "intersection"} for p in o.places)
                                )
                            )
                            and not (draft.pending and "transit" in goals)
                            and (draft.pending or not set(decision.goals) <= DISCUSSION)
                        ):
                            feedback.append(
                                "Area is resolved. Investigate requirements.places over the "
                                "default period instead of asking for clarification."
                            )
                            draft = None
                    if (
                        draft
                        and not draft.pending
                        and (o.places or discovery.candidates)
                        and prior.retarget
                        and prior.previous_housing
                        and not ws.housing
                        and not local_only
                        and not any(t["tool"] == "housing" for t in x.timeline)
                    ):
                        feedback.append(
                            "Select a fitting candidate or clarify area. Resume previous_housing "
                            "for this site. Omit old location fields."
                        )
                        draft = None
                    if (
                        draft
                        and not draft.pending
                        and prior.retarget
                        and prior.previous_rentals
                        and not ws.rentals
                        and not local_only
                        and not any(t["tool"] == "rentals" for t in x.timeline)
                    ):
                        feedback.append(
                            "Resume previous_rentals at the verified new location, "
                            "keeping budget and bedroom needs. If unknown clarify area."
                        )
                        draft = None
                    if (
                        draft
                        and not draft.pending
                        and not ws.rentals
                        and not ws.calculations
                        and not ws.transit
                        and not ws.tables
                        and not ws.housing
                        and not ws.profiles
                        and not ws.studies
                        and needs_scenario_math(message, draft.answer)
                    ):
                        # User-supplied arithmetic isn't a database observation. Nor should a
                        # plausible number go through the unrestricted discussion channel.
                        feedback.append(
                            "Use rentals metric split per scenario for supplied housing costs, "
                            "or calculations for other arithmetic. Do not report unchecked figures."
                        )
                        draft = None
                    if draft:
                        draft.visuals = decision.visuals
                        draft.topics = decision.topics or (
                            prior.discussion_topics if prior.retarget or discovery.results else []
                        )
                    if draft and (
                        o.mode == "recheck"
                        and not draft.evidence
                        and not draft.studies
                        and not draft.profiles
                        and not draft.housing
                        and not draft.rentals
                        and not draft.transit
                        or draft.pending
                        and draft.pending.slot in {"goal", "comparison", "period"}
                        and o.mode == "modify"
                        and (o.period or o.comparison)
                        and carry
                    ):
                        feedback.append("The scope is resolved. Use the requested measurement.")
                        x.clarification_slot = None
                        draft = None
                    if (
                        board
                        and draft
                        and not draft.pending
                        and not any(h.query.districts == [board] for h in draft.housing)
                        and (issue := resume_issue(board, prior, draft.evidence))
                    ):
                        feedback.append(issue)
                        draft = None
                    if draft and not draft.pending:
                        delivered = completion.check(required, o, draft)
                        delivered.audit(draft)
                        # A matching operation in memory isn't delivery. Ask for the missing
                        # observation or its citation without charging for an identical read.
                        for goal, gap in delivered.gaps.items():
                            if goal in proof.ids:
                                feedback.append(
                                    "Deliver the requested cells from " + ", ".join(proof.ids[goal])
                                )
                            else:
                                feedback.append(f"Still missing: {completion.HINT[goal]} · {gap}")
                    if draft and not draft.pending:
                        work.review(ws, decision, draft, feedback)
                    elapsed = milliseconds(start)
                    x.validation_ms += elapsed
                    x.semantic_ms += elapsed
                    if (
                        draft
                        and draft.answer
                        and not draft.pending
                        and (
                            draft.references
                            or draft.views
                            or draft.study_references
                            or any(
                                s.id in decision.sources
                                for s in [
                                    *draft.evidence,
                                    *draft.profiles,
                                    *draft.studies,
                                    *draft.housing,
                                    *draft.rentals,
                                    *draft.transit,
                                ]
                            )
                        )
                    ):
                        if best and set(x.completed) - set(best.execution.completed):
                            preserve(best, draft)
                            if (
                                not x.unanswered
                                and not work.pending
                                and not x.removed_claims
                                and all(t.coverage == "complete" for t in draft.evidence)
                            ):
                                draft.status = "success"
                                feedback.clear()
                        if feedback and (
                            not best or len(x.completed) > len(best.execution.completed)
                        ):
                            best = draft.model_copy(deep=True)
                    if (
                        not feedback
                        and not stalled
                        and language
                        and draft
                        and language_mismatch(decision.answer, language)
                        and not (ws.rentals or any(t.comparison for t in ws.transit))
                        and not re.search(r"双语|bilingual|both languages", message, re.I)
                    ):
                        # Repair only the public draft via the existing loop. No prior prose
                        # or locally rendered results are returned to the provider.
                        target = "Simplified Chinese" if zh else "English"
                        feedback = [
                            f"Wrong response language. Write the answer in {target} "
                            "using the existing evidence. Preserve scope and value slots."
                        ]
                        if draft.references or draft.study_references:
                            best = draft.model_copy(deep=True)
                        x.rounds[-1]["issues"] = ["response_language"]
                    if not feedback:
                        if recovery:
                            recovery.resolved = True
                            recovery.duration_ms = meter.elapsed() - recovery.offset_ms
                        return draft
                    stalled += 1
                else:
                    if any(not t.reused for t in ws.tables):
                        x.revisions += 1
                    if any(q.previous for q in decision.transit):
                        x.purpose = "revise"
                        x.relation = "modify"
                    errors = list(ws.errors)
                    previous_studies = len(ws.studies)
                    previous_profiles = len(ws.profiles)
                    previous_housing = len(ws.housing)
                    previous_rentals = len(ws.rentals)
                    previous_transit = len(ws.transit)
                    new = await ws.run(decision)
                    work.observe(ws)
                    reconcile_screen(goals, ws)
                    x.objectives = sorted(goals)
                    meter.check("tools", x.tool_calls)
                    failure = next(
                        (e["status"] for e in x.timeline if e["status"] in DB_FAILURES), None
                    )
                    if failure:
                        x.failure = failure
                        meter.failure(failure)
                        break
                    # The model may propose a read and its arithmetic together.
                    # Bind E cells only after the read and before the next review.
                    if decision.calculations:
                        ws.compute(decision.calculations)
                        meter.check("tools", x.tool_calls)
                    if (
                        ws.endpoint_prompt
                        and ws.pending_transit
                        and all(t.query.operation == "search" for t in ws.transit)
                        and not (ws.attempted or ws.studies or ws.profiles or ws.housing)
                        and not (ws.rentals or ws.calculations)
                    ):
                        # Ask before routing. A discovery card isn't a selected endpoint;
                        # leave synthesis of independent measurements to the normal loop.
                        x.unanswered = x.objectives
                        x.clarification_slot = "area"
                        return Reply(
                            status="clarify",
                            execution=x,
                            pending=Draft(slot="area"),
                            answer=ws.endpoint_prompt[0 if zh else 1],
                            transit=ws.transit,
                        )
                    fresh = {
                        (
                            t.query.key() if t.query else t.contrast.model_dump_json(),
                            t.coverage,
                            t.total,
                            tuple(r.model_dump_json() for r in t.rows),
                        )
                        for t in new
                    }
                    fresh.update(
                        (
                            "study",
                            s.query.model_dump_json(),
                            tuple(r.model_dump_json() for r in s.rows),
                        )
                        for s in ws.studies[previous_studies:]
                    )
                    fresh.update(
                        (
                            "profile",
                            s.query.model_dump_json(),
                            tuple(r.model_dump_json() for r in s.rows),
                        )
                        for s in ws.profiles[previous_profiles:]
                    )
                    fresh.update(
                        (
                            "housing",
                            h.query.model_dump_json(),
                            tuple(r.model_dump_json() for r in h.rows),
                        )
                        for h in ws.housing[previous_housing:]
                    )
                    fresh.update(
                        (
                            "rentals",
                            r.query.model_dump_json(),
                        )
                        for r in ws.rentals[previous_rentals:]
                    )
                    fresh.update(
                        (
                            "transit",
                            t.query.operation,
                            t.query.model_dump_json() if t.comparison is not None else "",
                            tuple(r.model_dump_json(exclude={"link"}) for r in t.rows),
                        )
                        for t in ws.transit[previous_transit:]
                    )
                    # Free-form numbers cannot manufacture progress indefinitely.
                    fresh.update(
                        ("calculation", c.op, tuple(c.refs)) for c in ws.calculations[prior_count:]
                    )
                    if fresh - facts:
                        facts.update(fresh)
                        stalled = 0
                        if recovery:
                            recovery.resolved = True
                            recovery.duration_ms = meter.elapsed() - recovery.offset_ms
                            recovery = None
                    else:
                        stalled += 1
                    feedback = list(
                        dict.fromkeys([*errors, *ws.errors, *x.rounds[-1].get("issues", [])])
                    )
                    x.rounds[-1]["remaining"] = sorted(
                        completion.check(required, o, ws).gaps.keys()
                        | (
                            goals
                            - capacity(o.observations(ws.tables), x)
                            - supported(
                                ws.studies,
                                ws.profiles,
                                ws.housing,
                                ws.rentals,
                                ws.transit,
                                question=ws.message,
                            )
                        )
                    )
                    if issue := period_issue(relative, ws.tables):
                        feedback.append(issue)
                    if work.pending and work.failures:
                        feedback.append(
                            "Still needed: "
                            + ", ".join(sorted(work.pending))
                            + ". Submit actions for these before answering."
                        )
                    if not feedback and not stalled:
                        continue
                    if stalled:
                        feedback.append("No new observations. Synthesize or change approach.")
            if stalled >= 2:
                continue
            x.repairs += 1
            reason = (
                "invalid_proposal"
                if x.rounds[-1]["status"] == "invalid_schema"
                else "invalid_calculation"
                if ws.errors and x.timeline and x.timeline[-1]["tool"] == "calculate"
                else "unsupported_statistic"
                if x.rounds[-1].get("omitted")
                else "missing_evidence"
                if x.rounds[-1]["status"] == "answer"
                else "invalid_action"
            )
            recovery = meter.recover(reason, "proposal_repair")
        if (
            (ws.pending_transit or discovery.results or discovery.candidates)
            and (not selected_places or ws.pending_transit)
            and not ws.attempted
            and not ws.profiles
            and not ws.studies
            and not ws.housing
            and not ws.rentals
            and not ws.transit
            and x.failure == "no_progress"
        ):
            x.unanswered = x.objectives
            x.clarification_slot = "area"
            choices = list(
                dict.fromkeys(
                    f"{p.name} ({p.borough.title()})" for p in discovery.candidates.values()
                )
            )
            prompt = (
                "可以告诉我你指的校区、街区或附近的交叉路口吗？不用提供门牌。"
                if zh
                else "Which campus, neighborhood or nearby intersection do you mean? "
                "No building number needed."
            )
            if ws.pending_transit:
                prompt = (
                    "还没确认通勤地点。请指定目的地的校区、公共地标或车站；同名车站请注明线路。"
                    "如果已选定起点，也请写明。无需门牌。"
                    if zh
                    else "Which campus, public landmark or station is the destination? "
                    "For a shared station name, include the service. Specify the starting point "
                    "if you have one. No home address needed."
                )
            return Reply(
                status="clarify",
                execution=x,
                pending=Draft(slot="area"),
                answer=prompt + ("\n\n" + " · ".join(choices[:4]) if choices else ""),
            )
        if (
            x.failure == "no_progress"
            and len(o.places) == 1
            and o.places[0].nearby
            and not (
                ws.tables or ws.studies or ws.profiles or ws.housing or ws.rentals or ws.transit
            )
        ):
            # An unresolved stretch is actionable, not a provider outage.
            place = o.places[0]
            discovery.add(place)
            x.unanswered = x.objectives
            x.clarification_slot = "area"
            return Reply(
                status="clarify",
                execution=x,
                pending=Draft(slot="area"),
                answer=(
                    f"{place.name} 涉及多个辖区。你想看哪一段？可以给附近的路口或街区名，不用门牌。"
                    if zh
                    else f"{place.name} has several district contexts. Which part interests you? "
                    "A cross street or neighborhood is enough, no building number needed."
                ),
            )
        if best and x.failure != "unverified":
            x.completed = best.execution.completed
            x.unanswered = sorted(goals - set(x.completed))
            x.delivered_by = best.execution.delivered_by
            x.validated = best.execution.validated
            x.grounded = best.execution.grounded
            return best.model_copy(update={"status": "partial", "execution": x, "follow_up": None})
        if (
            (ws.studies or ws.profiles or ws.housing or ws.rentals or ws.transit)
            and x.failure not in DB_FAILURES
            or ws.rentals
            and x.failure in {"database_timeout", "database_unavailable"}
        ):
            x.fallback = True
            # Structured cards survive a failed synthesis. Report their measured scope
            # without claiming completion of the overall recommendation.
            available = supported(
                ws.studies, ws.profiles, ws.housing, ws.rentals, ws.transit, question=ws.message
            )
            x.completed = sorted(set(x.objectives) & available)
            x.unanswered = sorted(set(x.objectives) - available)
            x.delivered_by = {
                goal: [
                    t.id
                    for t in ws.transit
                    if goal in supported([], transit=[t], question=ws.message)
                ]
                + [s.id for s in ws.studies if goal in supported([s])]
                + [p.id for p in ws.profiles if goal in supported([], [p])]
                + [r.id for r in ws.rentals if goal in supported([], rentals=[r])]
                + [h.id for h in ws.housing if goal in supported([], housing=[h])]
                for goal in x.completed
            }
            return Reply(
                status="partial",
                execution=x,
                studies=ws.studies,
                profiles=ws.profiles,
                housing=ws.housing,
                rentals=ws.rentals,
                transit=ws.transit,
                evidence=[t for t in ws.tables if not t.reused],
                hide_study_charts=no_visual(message),
                answer="解读未完成，以下是可核对的观测和计算。"
                if zh
                else "Interpretation incomplete. Review the observations and calculations below.",
            )
        usable = [t for t in ws.tables if not t.reused] if x.failure != "unverified" else []
        if restored and not usable and not ws.attempted and x.failure == "no_progress":
            # Validating an earlier result and publishing a compatible view are
            # independent of prose generation. Never use a stale or changed scope.
            if not delivery_issue(o, ws.tables, []) and not period_issue(relative, ws.tables):
                usable = ws.tables[:]
        if delivery_issue(o, usable, []):
            usable = supported_side(o, usable)
        if period_issue(relative, usable) or (board and resume_issue(board, prior, usable)):
            usable = []
        x.completed = []
        x.delivered_by = {}
        x.validated = x.grounded = False
        x.unanswered = x.objectives
        if usable:
            x.fallback = True
            meter.recover(x.failure, "renderer").resolved = True
            return Reply(
                status="partial",
                execution=x,
                evidence=usable,
                answer=fallback(usable, zh),
                views=[]
                if no_visual(message)
                else requested_views(message, usable, recovery_views(usable), prior.views, o),
            )
        return Reply(
            status=x.failure if x.failure in DB_FAILURES else "provider_failure",
            execution=x,
            answer="暂时无法完成分析，未生成新的结论。请重试。"
            if zh
            else "I couldn’t finish the analysis. No new finding was established. Please retry.",
        )


def completed_reads(proposals: dict[str, list], brief: Brief) -> list[str]:
    """All or none. Match typed selectors, not values, row counts or display order."""
    existing = {
        "queries": [t for t in brief.evidence if t.query and not t.reused],
        "studies": brief.study_results,
        "housing": brief.housing_results,
        "profiles": brief.profile_results,
        "transit": brief.transit_results,
        "rentals": brief.rental_results,
    }
    previous = brief.context.previous_transit
    matched = []
    for name, actions in proposals.items():
        for q in actions:
            if isinstance(q, Transit):
                try:
                    action = q.apply(previous)
                    old = previous[q.previous - 1] if q.previous else None
                    q = decision_checks.bind_limits(action, brief.question, old)
                except InvalidAction:
                    return []
            result = next((t for t in existing.get(name, []) if t.query == q), None)
            if not result:
                return []
            matched.append(result.id)
    return matched


def needs_scenario_math(message: str, answer: str) -> bool:
    """Do not accept unverified financial arithmetic as free-form discussion."""
    money = r"(?:\$\s*\d|\d\s*(?:美元|美金|dollars?|USD\b))"
    math = r"分摊|平分|合租|室友|节省|省多少|\b(?:split\w*|shar\w*|roommates?|sav\w*|per person)\b"
    return bool(
        re.search(money, message, re.I)
        and re.search(math, message, re.I)
        and re.search(money, answer, re.I)
    )


def action_envelope(raw: dict) -> dict:
    """Accept a named tool envelope, never arbitrary nested commands or arguments."""
    tools = {
        "queries",
        "studies",
        "profiles",
        "housing",
        "rentals",
        "transit",
        "contrasts",
        "calculations",
        "search_places",
    }
    direct = {k: [v] if k in tools and isinstance(v, dict) else v for k, v in raw.items()}
    if any(direct.get(k) for k in tools | {"answer", "clarify"}):
        return direct
    proposed = raw.get("actions") or raw.get("action")
    if not proposed and "tool" in raw:
        proposed = {k: raw[k] for k in ("tool", "arguments", "params") if k in raw}
    if isinstance(proposed, dict):
        proposed = [proposed]
    if not isinstance(proposed, list):
        return direct
    recovered: dict[str, list] = {}
    for action in proposed:
        if not isinstance(action, dict):
            return direct
        if set(action) in ({"tool", "arguments"}, {"tool", "params"}):
            name = action["tool"]
            if not isinstance(name, str) or name not in tools:
                return direct
            action = {name: action.get("arguments", action.get("params"))}
        if not action.keys() <= tools:
            return direct
        for k, v in action.items():
            values = v if isinstance(v, list) else [v]
            if not all(isinstance(element, dict) for element in values):
                return direct
            recovered.setdefault(k, []).extend(values)
    return {**direct, **recovered}


def normalize_action(kind: type, action: dict) -> dict:
    """Normalize synonymous API fields, never drop a failed route constraint to make a call fit."""
    item = dict(action)
    if kind in (Study, Profile, Housing, Query) and "end" in item and "end_inclusive" not in item:
        item["end_inclusive"] = item.pop("end")
    if kind in {Study, Profile, Query, Housing, Transit} and isinstance(
        item.get("districts"), list
    ):
        # A canonical three-digit code supplied as JSON text is still subject to
        # the normal district, borough and selected-place checks in Workspace.
        item["districts"] = [
            int(d) if isinstance(d, str) and re.fullmatch(r"[1-5][0-9]{2}", d) else d
            for d in item["districts"]
        ]
    if kind is Query:
        # A display request does not change the population or date window. Unknown
        # selectors still fail validation; never salvage a query by losing filters.
        for key in ("chart", "views", "visuals", "plot"):
            item.pop(key, None)
    if kind is Query and isinstance(item.get("baseline"), dict):
        item["baseline"] = normalize_action(Profile, item["baseline"])
    if kind is Transit:
        if (
            item.get("operation") in ("journey", "compare")
            and "date" not in item
            and isinstance(item.get("day"), str)
            and temporal.iso_day(item["day"])
        ):
            item["date"] = item.pop("day")
        # Legacy display flags must not become routing constraints.
        if (item.get("operation") == "compare" or "previous" in item) and isinstance(
            item.get("criteria", {}), dict
        ):
            criteria = dict(item.get("criteria", {}))
            for key in Criteria.model_fields.keys() - Transit.model_fields.keys():
                if key in item and key not in criteria:
                    criteria[key] = item.pop(key)
            if criteria:
                item["criteria"] = criteria
        elif isinstance(item.get("map"), bool):
            item.pop("map")
        if "end_inclusive" in item and "end" not in item:
            item["end"] = item.pop("end_inclusive")
    return item


def screen_goals(criteria: Criteria) -> set[str]:
    # Follow-ups often name only the changed constraint. Track the work still requested,
    # without carrying an indicator the user has explicitly switched off.
    goals = {"transit", "comparison"}
    if criteria.rent:
        goals.add("rentals")
    if criteria.heat or criteria.maintenance:
        goals.add("housing")
    if criteria.noise or criteria.heat_requests:
        goals.add("volume")
    return goals


def reconcile_screen(goals: set[str], ws: Workspace) -> None:
    """A revision may withdraw a source. Do not repeatedly request a deleted indicator."""
    screens = [t.comparison.criteria for t in ws.transit if t.comparison is not None]
    if not screens:
        return
    requested = set().union(*(screen_goals(c) for c in screens))
    prior = set().union(
        *(screen_goals(t.criteria) for t in ws.prior.previous_transit if t.criteria)
    )
    if not (ws.housing or ws.rentals or ws.tables or ws.studies or ws.profiles):
        # A generic 'housing' classification of a rental search is not a request for HPD.
        if "rentals" in requested and not re.search(
            r"违规|维修|维护|供暖|热水|\b(?:HPD|violations?|maintenance|heat(?:ing)?|hot water)\b",
            ws.message,
            re.I,
        ):
            goals.discard("housing")
        if ws.trace.purpose == "revise" or ws.trace.relation == "modify":
            for goal in (prior - requested) & {"volume", "housing", "rentals"}:
                if goal not in ws.trace.obligations:
                    goals.discard(goal)
    goals.update(requested)


def finalize_comparisons(reply: Reply) -> None:
    """Local delivery audit *after* synthesis. Do not feed availability back to the planner."""
    if reply.status not in {"success", "partial"}:
        return
    for result in reply.transit:
        if result.query.criteria is None:
            continue
        screen = result.comparison
        if screen is None or screen.missing:
            # No match under all limits is a legitimate outcome. No measurements for
            # an entire requested source, in contrast, means a partial investigation.
            reply.status = "partial"
            # Do not persist provider-dependent `unfinished` or derived selection in memory.


def calendar_notice(reply: Reply, objective: Objective, zh: bool) -> None:
    """Disclose observed cuts locally even if the model omitted the period."""
    if not temporal.research() or reply.status not in {"success", "partial"}:
        return
    windows = {
        "311": [w for t in reply.evidence if t.query for w in (t.query, t.query.baseline) if w]
        + [p.query for p in reply.profiles if p.query.denominator],
        "HPD": [p.query for p in reply.housing],
        "Weather": [s.query for s in reply.studies],
    }
    shown = {(q.start, q.end_inclusive) for group in windows.values() for q in group}
    if not shown:
        return
    if any(t.query and folds_case(t.query) for t in reply.evidence):
        method = (
            "按类别汇总时合并已核实的 HPD 类别大小写变体，精确筛选除外。"
            if zh
            else "Verified HPD case variants are grouped unless an exact label is selected."
        )
        reply.details = "\n\n".join(filter(None, (reply.details, method)))
    notes = []
    c = objective.comparison
    if c and c.before.start[:4] != c.after.start[:4]:
        periods = [(q.start, q.end_inclusive) for q in (c.before, c.after)]
        partial_311 = any(t.query and t.coverage != "complete" for t in reply.evidence)
        if partial_311:
            reply.status = "partial"
            notes.append("不能作整期同比。" if zh else "No full-period comparison yet.")
        elif all(p in shown for p in periods):
            matched = (
                c.before.start[4:] == c.after.start[4:]
                and c.before.end_inclusive[4:] == c.after.end_inclusive[4:]
            )
            label = (
                ("同期" if zh else "Matched dates")
                if matched
                else ("时段不同" if zh else "Unequal periods")
            )
            period_label = label + ": " + " vs ".join(" – ".join(p) for p in periods)
            if matched and all(p[0][:4] in reply.answer for p in periods):
                reply.details = "\n\n".join(filter(None, (reply.details, period_label)))
            else:
                notes.append(period_label)
        else:
            reply.status = "partial"
            notes.append(
                "缺少完整同期对照。"
                if zh
                else "Both comparison periods were not available in full."
            )
    for name, group in windows.items():
        if not group:
            continue
        info = temporal.source_windows().get(name.lower(), {})
        first = info.get("scoped_from") or info.get("first")
        last, complete = info.get("last"), info.get("complete_through")
        if not first or not last:
            continue
        alternate = name == "311" and objective.complete_month
        if alternate and not any(window(q) == objective.period for q in group):
            notes.append(
                f"311 记录截至 {last}，完整日截至 {complete}，所问月份尚不完整。"
                if zh
                else f"311 records through {last}, complete through {complete}; "
                "the requested month is not complete."
            )
        if any(q.end_inclusive > last or q.start < first for q in group) or (
            objective.period
            and not alternate
            and not c
            and (objective.period.start, objective.period.end_inclusive)
            not in {(q.start, q.end_inclusive) for q in group}
        ):
            reply.status = "partial"
            observed = {
                f"{max(q.start, first)} – {min(q.end_inclusive, last)}"
                for q in group
                if q.start <= last and q.end_inclusive >= first
            }
            label = "可用部分" if zh else "available portion"
            notes.append(f"{name} {label}: " + ", ".join(sorted(observed) or ["—"]))
        if complete and any(q.end_inclusive > complete and q.start <= last for q in group):
            notes.append(
                f"{name} "
                + (
                    f"{complete} 后为暂定或不完整观测。"
                    if zh
                    else f"after {complete} is provisional or incomplete."
                )
            )
        elif (
            objective.period
            and objective.period == window(group[0])
            and group[0].start.endswith("-01-01")
            and not group[0].end_inclusive.endswith("-12-31")
            and group[0].end_inclusive not in reply.answer
            and group[0].end_inclusive[:4] == last[:4]
            and complete
            and group[0].end_inclusive == complete
        ):
            end = group[0].end_inclusive
            notes.append(
                f"{name} " + (f"截至 {end}，非全年。" if zh else f"through {end}, not a full year.")
            )
    if notes:
        reply.answer += "\n\n" + " · ".join(notes)


def suggested_goals(brief: Brief, raw: dict) -> list[str]:
    o = brief.requirements
    goals = set()
    if o:
        if o.mode == "discuss" and raw.get("answer"):
            return ["discussion"]
        if o.metric:
            goals.add(
                {
                    "share": "share",
                    "share_delta": "share",
                    "rank": "ranking",
                    "rank_delta": "rank_change",
                    "contribution": "drivers",
                    "change": "comparison",
                    "count": "volume",
                    "daily": "time",
                    "hours": "closure",
                    "closed_percent": "closure",
                }[o.metric]
            )
        if o.comparison:
            goals.add("comparison")
        if o.grain:
            goals.add("time")
        if o.denominator == "local_mix":
            goals.add("mix")
    if raw.get("studies"):
        goals.add("weather")
    if raw.get("profiles"):
        goals.add("demographics")
    if raw.get("housing"):
        goals.add("housing")
    if raw.get("rentals"):
        goals.add("rentals")
    if raw.get("transit"):
        goals.add("transit")
    if raw.get("contrasts"):
        goals.add("comparison")
    return sorted(goals) or (["volume"] if raw.get("queries") else ["discussion"])


def no_visual(message: str) -> bool:
    if (
        research_loop.is_summary(message)
        and not display_request(message)
        and not wants_chart(message)
    ):
        return True
    if choice := display_request(message):
        return choice == "text"
    return bool(
        re.search(
            r"不(?:用|要|需要|必|画|展示|给)(?:任何)?(?:图|表格)|无需图|仅文字|只要文字|"
            r"no (?:chart|plot|visual|graph|table)|text only|without (?:a )?(?:chart|graph|table)",
            message,
            re.I,
        )
    )


def wants_chart(message: str) -> bool:
    return bool(
        re.search(
            r"图表|画.{0,8}图|一张图|走势图|条形图|柱状图|散点图|折线图|对比图|可视化|\b(?:plot|charts?|graphs?)\b",
            message,
            re.I,
        )
    )


def resolve_redraw(d: Decision, ws: Workspace, stalled: int) -> Decision:
    """An attempted redraw of a single edited series is a concrete read dependency.

    Only materialize a validated, unambiguous revision. Let the analyst handle
    new questions, multi-table work, unresolved dates and explicit comparisons.
    """
    o = ws.objective
    if (
        not d.answer
        or d.clarify
        or d.calculations
        or len(ws.tables) != 1
        or o.mode not in {"modify", "recall", "continue"}
        or o.comparison
        or o.target_year
        or o.compare_history
        or o.places
    ):
        return d
    t = ws.tables[0]
    q = t.query
    if not t.reused or not q or q.baseline or t.id not in ws.prior.previous_sources:
        return d
    proposed = next((v for v in d.views if v.source == t.id), None)
    if proposed and proposed.metric in {"hours", "closed_percent", "daily"} and not o.metric:
        o.metric = proposed.metric
    needs_closure = o.metric in {"hours", "closed_percent"} and not q.closure
    if not needs_closure and not (
        stalled
        and o.mode == "modify"
        and o.period
        and window(q) != o.period
        and (proposed or t.id in d.sources)
        and (o.grain or display_request(ws.message))
    ):
        return d
    # Discard the premature prose. Run through the same constraints, reader,
    # deduplication and timeout accounting as any model-initiated revision.
    o.mode = ws.trace.relation = "modify"
    patch = {"closure": True} if needs_closure else {}
    ws.trace.scope_repairs.append(["projection_read"])
    return Decision(goals=d.goals, purpose="revise", queries=[Query(revise=t.id, **patch)])


def requested_views(
    message: str,
    tables: list[Table],
    proposed: list[View],
    prior: list[View],
    objective: Objective,
) -> list[View]:
    """Resolve requested measure and rendering independently of the old view."""
    kind = display_request(message)
    measure = objective.metric
    if kind == "text":
        return []
    if not kind and measure == "count" and objective.mode in {"recall", "modify"}:
        if any(v.metric in {"daily", "closed_percent", "hours"} for v in prior):
            kind = next((v.kind for v in prior if v.kind in {"table", "line", "bar"}), "table")
    if not kind and measure not in {"daily", "closed_percent", "hours"}:
        return proposed
    selected = []
    for t in tables:
        if not t.query or len(t.rows) < 2:
            continue
        new = next((v for v in proposed if v.source == t.id), None)
        old = next((v for v in prior if v.source == t.id), None)
        format_ = kind or (new and new.kind) or (old and old.kind)
        if not format_ and objective.mode not in {"modify", "recall"}:
            continue
        metric = new.metric if new else old.metric if old else "count"
        if measure in {
            "daily",
            "closed_percent",
            "hours",
            "count",
            "share",
            "share_delta",
            "contribution",
        }:
            metric = measure
        kinds = display_requests(message) or [format_ or "table"]
        if (
            "table" in kinds
            and re.search(
                r"图和表|表和图|table and (?:a )?(?:chart|graph)|chart and (?:a )?table",
                message,
                re.I,
            )
            and not set(kinds).intersection({"line", "bar"})
        ):
            kinds.append(
                "line"
                if t.query.group_by and t.query.group_by[0] in {"day", "week", "month", "quarter"}
                else "bar"
            )
        selected.extend(View(source=t.id, kind=k, metric=metric) for k in kinds)
    return views(Decision(goals=["volume"], answer="view", views=selected), tables)


def primary_visuals(
    message: str, reply: Reply, *, pending_chart: bool = False, objective: Objective | None = None
) -> list[str] | None:
    """Respect explicit presentation requests. No model-created chart data."""
    if no_visual(message):
        return []
    choice = reply.visuals
    if choice is not None:
        choice = list(dict.fromkeys(k for k in choice if k in reply.execution.published_ids))
    kind = display_request(message)
    if reply.views and (
        kind or objective and objective.metric in {"daily", "closed_percent", "hours"}
    ):
        choice = list(dict.fromkeys([*(choice or []), *(v.source for v in reply.views)]))
    requested = pending_chart or wants_chart(message)
    table = kind == "table"
    if not requested and not table and choice and len(reply.studies) > 1:
        linked = {s.id for s in reply.studies if s.query.linked}
        if linked.intersection(choice):
            # When the planner selected a linked analysis, keep intermediate
            # observations in the inspector unless the user requested the chart.
            inputs = {s.id for s in reply.studies if s.query.operation in {"coverage", "summary"}}
            choice = [name for name in choice if name not in inputs]
    if (requested or table) and not (reply.housing or reply.rentals):
        # An E identifier alone does not draw a graphic. Select a compatible view
        # from the validated grain, retaining the original rows and scope.
        for source in reply.evidence:
            q = source.query
            if not q or len(source.rows) < 2 or any(v.source == source.id for v in reply.views):
                continue
            if choice and source.id not in choice:
                continue
            kind = "table"
            if requested and not table and len(q.group_by) == 1 and not q.baseline:
                kind = "line" if q.group_by[0] in {"day", "week", "month", "quarter"} else "bar"
            metric = objective.metric if objective else None
            view = View(
                source=source.id,
                kind=kind,
                metric=metric
                if metric
                in {"daily", "hours", "closed_percent", "share", "share_delta", "contribution"}
                else "count",
            )
            reply.views.extend(
                views(Decision(goals=["volume"], answer="view", views=[view]), [source])
            )
        if not choice and reply.views:
            choice = [v.source for v in reply.views]
        if requested and any(v.kind == "line" for v in reply.views):
            # A paired seasonal request should not silently collapse the weather panel.
            for study in reply.studies:
                if study.query.operation == "summary" and study.series:
                    choice = list(dict.fromkeys([*(choice or []), study.id]))
    if reply.rentals and (requested or re.search(r"表格|一张表|对比表|\btable\b", message, re.I)):
        candidates = [r.id for r in reply.rentals if r.available]
        if candidates and (not choice or re.search(r"租|挂牌|rent|ZORI|SAFMR", message, re.I)):
            return list(dict.fromkeys([candidates[0], *(choice or [])]))
    if (
        not choice
        and reply.housing
        and requested
        and (
            re.search(r"HPD|违规|violations?", message, re.I)
            or not (reply.evidence or reply.profiles or reply.studies)
        )
    ):
        candidates = [h.id for h in reply.housing if len(h.rows) > 1]
        if candidates:
            return candidates[:1]
    if requested and not choice:
        for sources in (reply.views, reply.profiles, reply.studies):
            if sources:
                first = sources[0]
                return [first.source if isinstance(first, View) else first.id]
    if not choice and table:
        # A request for a table can be satisfied using the existing category
        # comparisons. The client verifies compatibility before aligning rows.
        tables = [t.id for t in reply.evidence if t.query and t.query.group_by == ["category"]]
        if tables:
            return tables
    if reply.transit and not (requested or table):
        journeys = [t.id for t in reply.transit if t.query.operation in {"journey", "compare"}]
        if journeys:
            return journeys
    if reply.rentals and not choice:
        return [r.id for r in reply.rentals]
    if (requested or table) and not choice:
        return reply.execution.published_ids[:1]
    if (
        not (
            requested
            or table
            or reply.housing
            or reply.transit
            or reply.studies
            or reply.profiles
            or reply.rentals
        )
        and reply.references
        and all(t.query and not t.query.group_by and not t.query.baseline for t in reply.evidence)
    ):
        return []
    if choice is None:
        return list(dict.fromkeys(v.source for v in reply.views))
    return choice


def recovery_views(tables: list[Table]) -> list[View]:
    return [
        View(
            source=t.id,
            kind="table",
            metric="share"
            if t.query.all_categories_base and all(row.share is not None for row in t.rows)
            else "count",
        )
        for t in tables
        if t.query and (t.query.baseline or len(t.query.group_by) >= 2) and len(t.rows) > 1
    ]


def schema_hints(exc: ValidationError) -> list[str]:
    criteria = [key for key, field in Criteria.model_fields.items() if not field.exclude]
    known = (
        set(Decision.model_fields)
        | set(Query.model_fields)
        | set(Study.model_fields)
        | set(Profile.model_fields)
        | set(Housing.model_fields)
        | set(Rental.model_fields)
        | set(Transit.model_fields)
        | set(criteria)
        | set(Draft.model_fields)
        | set(Contrast.model_fields)
        | set(Calculation.model_fields)
    )
    safe = {
        "No district ACS rates. Use boroughs or district context_metric.",
        "Use group_by:[district] and context_metric without associate.",
        "Outside weather window",
        "Outside HPD issuance window",
        "No ACS one-year tracts; use ACS five-year for CDTA context",
        "Use complete 311 dates for normalized comparisons",
        "Choose one HPD selector: conditions, categories or orders",
        "Use one area then one HPD breakdown",
        "Use district grouping, never a partial borough denominator",
        "HPD top only for category, order or detail",
        "Compare 311 by area or month, not by HPD dimensions",
        "HPD association requires three or more distinct boroughs",
        "Specify 311 categories for association",
        "Choose citywide or selected areas",
        "Give metrics alone or a denominator for linked profiles",
        "CDTA context only; use boroughs for normalization",
        "Association needs at least three separate boroughs",
        "Use a nonempty weather interval",
        "Use one district per study",
        "311 filters, bins and lags need association or sensitivity",
        "Compare stations separately",
        "Lag outside selected window",
        "Duplicate dimension or selection",
        "Use exact catalog categories",
        "Use exact agency codes",
        "Contradictory filters",
        "Inconsistent reported districts",
        "Choose one time grain",
        "Top needs a final non-time dimension",
        "Submit actions or a final answer",
        "All-category base requires category last and a selection",
        "Use YYYY-MM-DD",
        "Baseline needs non-time groups and counts only",
        "Baseline must differ from the target period",
        "Order and leaders require baseline",
        "Choose revise or focus",
    }
    hints = set()
    for issue in exc.errors(include_input=False):
        field = ".".join(k for k in issue["loc"] if k in known) or "decision"
        msg = issue["msg"].removeprefix("Value error, ")
        if "criteria" in issue["loc"]:
            hints.add("Nested compare criteria allow ONLY: " + ", ".join(criteria))
        elif "transit" in issue["loc"]:
            hints.add("Transit allows ONLY: " + ", ".join(Transit.model_fields))
        if "queries" in issue["loc"] and issue["type"] == "extra_forbidden":
            hints.add("Queries allow ONLY these keys: " + ", ".join(Query.model_fields))
        if "rentals" in issue["loc"]:
            hints.add(
                "Rentals allows ONLY: "
                + ", ".join(Rental.model_fields)
                + ". Monthly YYYY-MM; omit dates for latest. ZIP only for "
                "ZORI or SAFMR. Use places for neighborhoods. StreetEasy 0/1/2 BR only."
            )
        if "housing" in issue["loc"] and issue["type"] == "extra_forbidden":
            hints.add("Housing allows ONLY these keys: " + ", ".join(Housing.model_fields))
        if "profiles" in issue["loc"] and issue["type"] == "extra_forbidden":
            hints.add("Profiles allow ONLY these keys: " + ", ".join(Profile.model_fields))
        if "studies" in issue["loc"] and issue["type"] == "extra_forbidden":
            hints.add("Studies allow ONLY these keys: " + ", ".join(Study.model_fields))
        if issue["type"] == "literal_error" and field.split(".")[-1] in {
            "variable",
            "operation",
            "grain",
            "method",
            "denominator",
            "group_by",
            "order",
            "metric",
        }:
            allowed = issue.get("ctx", {}).get("expected", "")
            if len(allowed) < 260:
                hints.add(f"{field}: allowed {allowed}")
        hints.add(f"{field}: {msg if msg in safe else issue['type']}")
    return sorted(hints)


def preserve(old: Reply, new: Reply) -> None:
    """A later tool step may supply only the missing objective."""
    x = new.execution
    if not set(old.execution.completed) - set(x.completed):
        return
    old_refs = set(old.references + old.study_references)
    new_refs = set(new.references + new.study_references)
    if (
        old_refs
        and new_refs <= old_refs
        and old.studies
        and new.studies
        and not (old.rentals or new.rentals or new.transit or new.housing or new.profiles)
        and {s.id for s in new.studies} <= {s.id for s in old.studies}
    ):
        # A second draft with the same measurements cannot supply a missing
        # quantitative result by restating the explanation in different words.
        x.record("redundant_synthesis")
        return
    if {
        t.id
        for t in old.evidence + old.studies + old.housing + old.profiles + old.transit + old.rentals
    } - {
        t.id
        for t in new.evidence + new.studies + new.housing + new.profiles + new.transit + new.rentals
    }:
        new.answer = old.answer + "\n\n" + new.answer
    new.references = old.references + new.references
    new.study_references = old.study_references + new.study_references
    new.studies = list({s.id: s for s in old.studies + new.studies}.values())
    new.profiles = list({p.id: p for p in old.profiles + new.profiles}.values())
    new.housing = list({h.id: h for h in old.housing + new.housing}.values())
    new.rentals = list({r.id: r for r in old.rentals + new.rentals}.values())
    new.transit = list({t.id: t for t in old.transit + new.transit}.values())
    new.views = old.views + [v for v in new.views if v not in old.views]
    new.evidence = list({t.id: t for t in old.evidence + new.evidence}.values())
    x.completed = sorted(set(old.execution.completed + x.completed))
    x.delivered_by = {**old.execution.delivered_by, **x.delivered_by}
    x.unanswered = sorted(set(x.objectives) - set(x.completed))


def review(
    message: str,
    d: Decision,
    tables: list[Table],
    x: Trace,
    zh: bool,
    relative: Dates | None = None,
    objective: Objective | None = None,
    *,
    calculations: list[Result] | None = None,
    previous_views: list[View] | None = None,
) -> tuple[Reply, list[str]]:
    o = objective or Objective()
    discussion = set(x.objectives) <= DISCUSSION
    candidates = o.observations(tables)
    ids = set(d.sources) | set(re.findall(r"\[(E\d+)\.", d.answer)) | {v.source for v in d.views}
    ids.update(ref.partition(".")[0] for c in calculations or [] for ref in c.refs)
    chosen = dependencies([t for t in candidates if t.id in ids], candidates) or candidates
    if (
        o.mode in {"modify", "recall"}
        and not o.comparison
        and not o.compare_history
        and not o.places
        and len(o.boroughs or []) <= 1
        and (display_request(message) or o.metric in {"daily", "closed_percent", "hours"})
        and not any(t.contrast for t in chosen)
    ):
        chosen = [t for t in chosen if not delivery_issue(o, [t], [])]
    prose = bind(
        d.answer,
        chosen,
        o.comparison,
        calculations=calculations,
        question=message,
        discussion=discussion,
        places=o.places,
    )
    x.answer_checks += 1
    if x.rounds:
        x.rounds[-1]["omitted"] = prose.rejected
    x.checked_metrics += len(prose.references)
    x.removed_claims += prose.rejected
    x.verification_issues = sorted(set(x.verification_issues) | prose.issues)
    if d.clarify:
        x.clarification_slot = d.clarify.slot
        x.unanswered = x.objectives
        return Reply(
            status="clarify",
            execution=x,
            answer=prose.text or clarification(d.clarify.slot, zh),
            pending=d.clarify,
        ), []
    visible = {ref.partition(".")[0] for ref in prose.references}
    presented = []
    if not discussion and not no_visual(message):
        presented = [
            v
            for v in views(d, chosen)
            if not any(t.id == v.source and t.reused for t in chosen)
            or re.search(r"画|图|表格|用表|列表|chart|plot|visual|\btable\b", message, re.I)
        ]
        presented = requested_views(message, chosen, presented, previous_views or [], o)
        mixes = [
            t
            for t in chosen
            if t.id in visible
            and not t.reused
            and t.query
            and not t.query.baseline
            and t.query.group_by == ["borough", "category"]
            and len(t.rows) <= 40
        ]
        if not presented and len(mixes) == 1 and "mix" in x.objectives:
            auto = View(source=mixes[0].id, kind="composition", metric="share")
            presented = views(d.model_copy(update={"views": [auto]}), mixes)
    visible.update(v.source for v in presented)
    # Advice can name a relevant category without narrating the table. Keep the
    # explicit evidence inspectable. Required numerical measures still have to
    # pass check_delivery; a bare source ID cannot stand in for a count or rank.
    if not prose.rejected and not set(x.objectives) - (
        DISCUSSION | {"mix", "geography", "comparison"}
    ):
        visible.update(d.sources)
    delivered = dependencies(
        [t for t in chosen if t.id in visible or (t.id in ids and t.coverage == "unavailable")],
        chosen,
    )
    feedback = []
    if not discussion and tables and not candidates:
        feedback.append(
            "Old scope only. Use queries with revise and the new selectors before citing a view."
        )
    if not discussion and (
        issue := period_issue(relative, delivered) or delivery_issue(o, delivered, prose.references)
    ):
        feedback.append(issue)
        delivered, presented, prose.references, prose.text = [], [], [], ""
    available = capacity(delivered, x)
    if o.places and delivered and not feedback:
        available.add("geography")
    if not prose.text and presented and o.mode == "recall" and not d.calculations:
        prose.text = "\n".join(scope(t, zh) for t in delivered if t.query)
    check_delivery(x, delivered, prose.references, presented, available, feedback, prose.derived)
    missing = set(x.objectives) - available | (set(d.missing) & set(x.objectives))
    shown = prose.derived | {v.metric for v in presented}
    if not discussion and (issue := metric_issue(o, delivered, prose.references, shown)):
        feedback.append(issue)
        relevant = {
            "closed_percent": {"closure"},
            "hours": {"closure"},
            "daily": {"time"},
            "share_delta": {"comparison", "share"},
            "change": {"comparison"},
        }
        missing.update(set(x.objectives) & relevant.get(o.metric, set()))
    x.completed = sorted(set(x.objectives) - missing)
    x.unanswered = sorted(missing)
    x.delivered_by = {k: v for k, v in x.delivered_by.items() if k in x.completed}
    if missing and not feedback and (missing - set(d.missing) or missing - capacity(chosen, x)):
        feedback.append(
            "Complete the missing parts using existing evidence or a new tool: "
            + ", ".join(sorted(missing))
        )
    requested = display_request(message)
    if (
        requested in {"line", "bar", "table"}
        and delivered
        and not presented
        and any(t.query and t.query.group_by for t in delivered)
    ):
        # A missing axis or null metric is a retrieval problem. Let the analyst
        # change grain when permitted. Never call a different chart a success.
        feedback.append(
            "The requested view cannot be drawn from these rows. Check the metric and "
            "coverage. For gaps use a coarser grain if allowed, or explain the limitation."
        )
        missing.add("time" if requested == "line" else "volume")
        x.unanswered = sorted(missing)
        x.completed = sorted(set(x.completed) - missing)
        x.delivered_by = {k: v for k, v in x.delivered_by.items() if k not in missing}
        prose.text = ""
    if not prose.text:
        feedback.append(
            "No usable answer. Use existing measured results or explain without invented data."
        )
    # A localized omission is not an invitation to regenerate surviving content.
    if prose.rejected and prose.text and (prose.references or discussion or presented):
        feedback.clear()
        if not prose.references and not presented:
            missing.update(x.objectives)
            x.completed = []
            x.unanswered = sorted(missing)
            x.delivered_by = {}
    x.validated = bool(prose.text)
    x.grounded = x.validated and bool(prose.references)
    x.explanation_source = "validated_model" if x.validated else None
    status = (
        "partial"
        if missing or feedback or prose.rejected or any(t.coverage != "complete" for t in delivered)
        else "success"
    )
    if delivered and all(t.coverage == "unavailable" for t in delivered):
        status = "unavailable"
        feedback.clear()
    if (
        delivered
        and o.comparison
        and o.comparison.overlap
        and not re.search(r"子集|包含|重叠|overlap|subset|contained|nested", prose.text, re.I)
    ):
        prose.text += (
            "\n\n两个时段有重叠，不能当作独立样本。"
            if zh
            else "\n\nThe periods overlap; these are not independent samples."
        )
    return Reply(
        status=status,
        answer=prose.text,
        topics=d.topics,
        execution=x,
        evidence=delivered,
        references=prose.references,
        views=presented,
        follow_up=suggestion(d.follow_up, delivered) if status == "success" else None,
    ), feedback
