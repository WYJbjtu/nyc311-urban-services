"""Local turn snapshots and a cancellable, two-lane analytical workspace."""

import asyncio
import re
import secrets
import sqlite3
import subprocess
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from time import monotonic, perf_counter

from fastapi import HTTPException
from sqlalchemy import Connection

from backend.app.ai import (
    area_comparison,
    candidate_plans,
    decision_checks,
    endpoints,
    housing,
    profiles,
    rental_scope,
    rentals,
    semantic,
    temporal,
    transit_tools,
    trip_resume,
    weather,
)
from backend.app.ai.calculation import Calculation, Result, calculate
from backend.app.ai.contracts import Dates, DBOperation
from backend.app.ai.datasets import Study, StudyResult
from backend.app.ai.decisions import Context, Decision, Reply, Trace
from backend.app.ai.decomposition import folds_case
from backend.app.ai.geography import PublicArea
from backend.app.ai.investigations import Investigation, check_contrast
from backend.app.ai.meaning import Objective, constrain, issue_labels, preserve_measure, window
from backend.app.ai.metrics import check_series, operands
from backend.app.ai.place_tools import Discovery
from backend.app.ai.profiles import Profile, ProfileResult
from backend.app.ai.registry import Snapshot
from backend.app.ai.resources import Meter, now
from backend.app.ai.semantic import Contrast, InvalidAction, Query, Table, Unverified
from backend.app.ai.telemetry import ACTIVE_OP, milliseconds
from backend.app.ai.transit_tools import Transit, TransitResult
from backend.app.db.reader import DatabaseUnavailable, QueryTimeout, SchemaUnavailable
from backend.app.schemas.geography import DISTRICTS
from backend.app.services.transit_geo import AmbiguousPlace, UnresolvedPlace


@dataclass(frozen=True)
class Memory:
    session: str
    conversation: str
    context: Context
    tables: list[Table]
    question: str
    finding: str
    created: float
    sequence: int
    archive: tuple[Investigation, ...] = ()


class Conversations:
    """Opaque capability per turn. Immutable branches make retry and cancel non-destructive."""

    def __init__(self) -> None:
        self.entries: OrderedDict[str, Memory] = OrderedDict()

    def get(self, key: str | None, session: str, conversation: str) -> Memory | None:
        while self.entries and next(iter(self.entries.values())).created < monotonic() - 7200:
            self.entries.popitem(last=False)
        if not key:
            return None
        previous = self.entries.get(key)
        if not previous or (previous.session, previous.conversation) != (session, conversation):
            raise HTTPException(409, "conversation_expired")
        return previous

    def save(
        self,
        reply: Reply,
        context: Context,
        tables: list[Table],
        message: str,
        sequence: int,
        archive: tuple[Investigation, ...] = (),
    ) -> None:
        x = reply.execution
        key = secrets.token_hex(32)
        reply.parent = key
        self.entries[key] = Memory(
            x.session_id,
            x.conversation_id,
            context,
            tables,
            message,
            reply.answer,
            monotonic(),
            sequence,
            archive,
        )
        while len(self.entries) > 128:
            self.entries.popitem(last=False)


def dependencies(selected: list[Table], available: list[Table]) -> list[Table]:
    ids = {
        r.partition(".")[0]
        for t in selected
        if t.contrast
        for r in [t.contrast.before, t.contrast.after]
    }
    return [t for t in available if t in selected or t.id in ids]


def compact(selected: list[Table], available: list[Table]) -> list[Table]:
    """Bound recall, not the investigation. Prefer recently cited tables and their inputs."""
    kept = []
    for t in reversed([*available, *selected]):
        group = dependencies([t], available)
        if len(kept) + len(group) > 8:
            continue
        for member in group:
            if member not in kept:
                kept.append(member)
    return list(reversed(kept))


class Workspace:
    def __init__(
        self, memory: Memory | None, snapshot: Snapshot, meter: Meter, emit: Callable[[str], None]
    ) -> None:
        self.tables = (
            [t.model_copy(update={"reused": True}) for t in memory.tables] if memory else []
        )
        self.sequence = memory.sequence if memory else 0
        self.meter = meter
        self.trace: Trace = meter.trace
        self.snapshot = snapshot
        self.emit = emit
        self.objective = Objective()
        self.discovery = Discovery()
        self.relative_only: Dates | None = None
        self.attempted: list[Query] = []
        self.studies: list[StudyResult] = []
        self.profiles: list[ProfileResult] = []
        self.housing: list[housing.HousingResult] = []
        self.rentals: list[rentals.RentalResult] = []
        self.transit: list[TransitResult] = []
        self.failed_actions: set[tuple[str, str, str]] = set()
        self.pending_transit: Transit | None = None
        self.pending_role: trip_resume.Role | None = None
        self.bound_endpoint: tuple[trip_resume.Role, str] | None = None
        self.endpoint_prompt: tuple[str, str] | None = None
        self.message = ""
        self.prior = Context()
        self.errors: list[str] = []
        self.calculations: list[Result] = []
        self.seen = {
            t.query.key() if t.query else t.contrast.model_dump_json() for t in self.tables
        }
        self.lanes = asyncio.Semaphore(2)

    def compute(self, actions: list[Calculation]) -> None:
        x = self.trace
        tables = self.objective.observations(self.tables)
        for action in actions:
            dependencies = tuple(v for v in action.args if isinstance(v, str))
            attempt = (
                "calculate",
                action.model_dump_json(),
                str(
                    [
                        item.id
                        for item in (*tables, *self.calculations)
                        if any(v.split(".")[0] == item.id for v in dependencies)
                    ]
                ),
            )
            if attempt in self.failed_actions:
                x.repeated_tools += 1
                self.errors.append("Correct the failed calculation operands before retrying.")
                break
            if action.model_dump_json() in self.seen:
                x.repeated_tools += 1
                self.errors.append("Use the earlier calculation ID; submit only new operations.")
                break  # Do not shift a later result onto this slot.
            self.emit("calculate")
            start = perf_counter()
            x.tool_calls += 1
            event = {
                "tool": "calculate",
                "tool_id": f"{x.run_id}:T{x.tool_calls}",
                "operation": action.op,
                "batch": x.model_calls,
                "offset_ms": self.meter.elapsed(),
                "dimensions": [],
                "inputs": [v for v in action.args if isinstance(v, str)],
                "status": "invalid_parameters",
            }
            x.timeline.append(event)
            try:
                result = calculate(
                    action,
                    tables,
                    f"C{len(self.calculations) + 1}",
                    self.objective.comparison,
                    previous=self.calculations,
                )
                self.seen.add(action.model_dump_json())
                self.calculations.append(result)
                event.update(status="complete", evidence_id=result.id)
            except InvalidAction as exc:
                self.failed_actions.add(attempt)
                self.errors.append(str(exc) or "Use existing calculation inputs.")
                # Never shift a later placeholder onto an earlier failed expression.
                break
            finally:
                event["tool_ms"] = milliseconds(start)

    async def read[T](self, aggregate: Callable[[Connection], T]) -> T:
        x = self.trace
        start = perf_counter()
        op = DBOperation(
            operation_id=f"{x.run_id}:D{len(x.operations) + 1}",
            batch=x.model_calls,
            offset_ms=self.meter.elapsed(),
        )
        x.operations.append(op)
        result = []

        def work(c: Connection) -> None:
            before = perf_counter()
            semantic.verify(c)
            verified = milliseconds(before)
            result.append((aggregate(c), verified))

        token = ACTIVE_OP.set(op)
        op.status = "failed"
        try:
            await self.snapshot(work)
            table, verification_ms = result[0]
            x.verification_ms += verification_ms
            op.status = "completed"
            return table
        except asyncio.CancelledError:
            op.status = "cancelled"
            raise
        finally:
            op.duration_ms = milliseconds(start)
            ACTIVE_OP.reset(token)

    async def fetch(self, q: Query, eid: str) -> Table:
        return await self.read(lambda c: semantic.aggregate(c, q, eid))

    def event_dates(self, params: dict, *sources: str) -> None:
        o = self.objective
        period = o.period
        if temporal.research() and o.comparison:
            proposed = Dates(start=params["start"], end_inclusive=params["end_inclusive"])
            if proposed not in (o.comparison.before, o.comparison.after):
                raise InvalidAction("Use each requested comparison window separately.")
            period = proposed
        if period:
            try:
                overlap = temporal.event_span(period, *sources)
            except ValueError:
                raise InvalidAction(
                    "No common coverage. Name the gap and try independent sources."
                ) from None
            if overlap != period.model_dump():
                self.errors.append(
                    "Only a subset of requested dates available. Name the observed window and gap."
                )
            params.update(overlap)

    async def profile(self, q: Profile, event: dict) -> None:
        o = self.objective
        params = q.model_dump()
        if o.city_only:
            params.update(citywide=True, boroughs=[], districts=[])
        elif len(o.places) == 1 and len(o.boroughs) == 1:
            place = o.places[0]
            codes = o.districts or []
            if place.nearby and q.districts:
                if not set(q.districts) <= set(place.nearby):
                    raise InvalidAction("Use verified adjacent districts or the parent borough.")
                codes = q.districts
            if q.denominator:
                if q.districts or not q.boroughs:
                    raise InvalidAction(
                        "Use CDTA context only, or explicitly request a borough rate."
                    )
                codes = []
            params.update(citywide=False, boroughs=[place.borough], districts=codes)
        elif o.districts and not q.denominator:
            params.update(citywide=False, districts=o.districts, boroughs=o.boroughs or [])
        elif o.places:
            permitted = {
                code for p in o.places for code in [p.district, *p.nearby] if code is not None
            }
            if q.districts and not set(q.districts) <= permitted:
                raise InvalidAction("Choose only verified districts for the selected places.")
            if not q.districts and (not q.boroughs or not set(q.boroughs) <= set(o.boroughs)):
                params.update(citywide=False, boroughs=o.boroughs)
        elif o.boroughs and not q.citywide:
            # A reference comparison may intentionally include peers; never drop the target.
            if (q.boroughs and not set(q.boroughs).intersection(o.boroughs)) or (
                not q.boroughs and not q.denominator
            ):
                params.update(boroughs=o.boroughs)
        if q.denominator:
            self.event_dates(params, "311", *(["weather"] if q.exposure else []))
            for k in ("categories", "exclude", "agencies"):
                if getattr(o, k) is not None:
                    params[k] = getattr(o, k)
            if o.numerator and o.categories is None and not params["categories"]:
                params["categories"] = [o.numerator]
            for key in ("categories", "exclude"):
                params[key] = issue_labels(params[key], self.message)
        try:
            repaired = [k for k, v in q.model_dump().items() if params[k] != v]
            q = Profile.model_validate(params)
        except ValueError:
            raise InvalidAction("Check ACS geography, complaint filters and period.") from None
        if repaired:
            self.trace.scope_repairs.append(repaired)
        key = q.model_dump_json()
        if key in self.seen:
            self.trace.repeated_tools += 1
            raise InvalidAction("Reuse profile_results; don't repeat this projection.")
        self.seen.add(key)
        self.emit("profiles")
        totals = None
        if q.denominator:
            before = perf_counter()
            try:
                totals = await self.read(lambda c: profiles.counts(c, q))
            finally:
                self.trace.db_ms += milliseconds(before)
        result = await asyncio.to_thread(profiles.analyze, q, f"A{len(self.profiles) + 1}", totals)
        self.profiles.append(result)
        profiles.align_comparisons(self.profiles)
        event.update(status="complete", evidence_id=result.id, rows=len(result.rows))
        self.emit("observed:1")

    async def housing_read(self, q: housing.Housing, event: dict) -> None:
        o = self.objective
        params = q.model_dump()
        if self.prior.retarget and o.places and len(self.prior.previous_housing) == 1:
            old = self.prior.previous_housing[0]
            for key in (
                "start",
                "end_inclusive",
                "classes",
                "status",
                "notice",
                "compare_311",
                "request_agencies",
            ):
                if key not in q.model_fields_set:
                    params[key] = getattr(old, key)
            if not (q.conditions or q.orders or q.categories):
                params.update(
                    conditions=old.conditions, orders=old.orders, categories=old.categories
                )
            params.update(boroughs=[], districts=[])
            q = housing.Housing.model_validate(params)
        if (
            self.rentals
            and not q.compare_311
            and not q.split
            and not q.associate
            and rental_scope.NOISE.search(self.message)
            and not re.search(
                r"不要.{0,6}(?:311|噪)|no (?:311|noise)|without 311", self.message, re.I
            )
        ):
            # The paired operation preserves the HPD denominator and keeps request
            # counts separate. It cannot measure sound levels or hours of exposure.
            params["compare_311"] = [c for c in o.categories or [] if c.startswith("Noise")] or [
                "Noise - Residential",
                "Noise - Street/Sidewalk",
            ]
        params["compare_311"] = issue_labels(params["compare_311"], self.message)
        self.event_dates(params, "hpd", *(["311"] if params["compare_311"] else []))
        # A public place authorizes only its verified contexts, never a guessed district.
        if o.places:
            allowed = list(
                dict.fromkeys(
                    d for p in o.places for d in (p.nearby or ([p.district] if p.district else []))
                )
            )
            parents = list(dict.fromkeys(p.borough for p in o.places))
            if not set(q.districts) <= set(allowed) or not set(q.boroughs) <= set(parents):
                raise InvalidAction("Use only verified HPD district contexts or their boroughs.")
            if allowed and q.area != "borough":
                params.update(districts=q.districts or allowed, boroughs=[])
            elif q.area == "district":
                raise InvalidAction("No verified regular district. Use borough background only.")
            else:
                params.update(boroughs=q.boroughs or parents)
        elif o.city_only:
            params.update(boroughs=[], districts=[], group_by=[q.split] if q.split else [])
        elif o.districts:
            if q.districts and not set(q.districts) <= set(o.districts):
                raise InvalidAction("Use the requested HPD districts.")
            params.update(districts=q.districts or o.districts, boroughs=[])
        elif o.boroughs:
            if q.districts and not {DISTRICTS[d][0] for d in q.districts} <= set(o.boroughs):
                raise InvalidAction("Use HPD districts in the requested boroughs.")
            if (q.boroughs and not set(q.boroughs).intersection(o.boroughs)) or (
                not q.boroughs and not q.districts and q.area != "borough"
            ):
                params.update(boroughs=o.boroughs)
        try:
            aligned = housing.Housing.model_validate(params)
        except ValueError:
            raise InvalidAction("Check HPD place grouping and issuance window.") from None
        if aligned != q:
            self.trace.scope_repairs.append(
                [k for k in params if getattr(aligned, k) != getattr(q, k)]
            )
        q = aligned
        event.update(
            dimensions=q.group_by,
            inputs=["hpd"]
            + (["nyc311"] if q.compare_311 else [])
            + ([q.survey] if q.survey else []),
        )
        key = "housing:" + q.model_dump_json()
        if key in self.seen:
            self.trace.repeated_tools += 1
            raise InvalidAction("Reuse housing_results; do not repeat the same operation.")
        self.seen.add(key)
        self.emit("housing")
        start = perf_counter()
        try:
            totals = await self.read(lambda c: housing.counts(c, q)) if q.compare_311 else None
            result = await asyncio.to_thread(
                housing.analyze, q, f"H{len(self.housing) + 1}", totals
            )
        finally:
            self.trace.db_ms += milliseconds(start)
        self.housing.append(result)
        event.update(status="complete", evidence_id=result.id, rows=len(result.rows))
        self.emit("observed:1")

    def supplied_numbers(self) -> set[float]:
        return {
            float(v.replace(",", ""))
            for v in re.findall(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?", self.message)
        }

    async def rental_read(self, q: rentals.Rental, event: dict) -> None:
        o = self.objective
        prior = self.prior.previous_rentals
        revised_commute = bool(
            self.prior.previous_transit and self.transit and self.prior.previous_rentals
        )
        aligned = rental_scope.align(
            q, o, self.message, prior, self.prior.retarget or revised_commute
        )
        hint = self.prior.pending_rental_window
        if (
            hint
            and self.prior.pending
            and aligned.metric in {"asking", "inventory", "zori"}
            and not (aligned.start or aligned.end or aligned.months or aligned.order)
        ):
            aligned = rentals.Rental.model_validate(
                {
                    **aligned.model_dump(),
                    "start": hint.start,
                    "end": hint.end,
                    "months": hint.months,
                }
            )
        if aligned != q:
            self.trace.scope_repairs.append(
                [k for k in rentals.Rental.model_fields if getattr(aligned, k) != getattr(q, k)]
            )
        q = aligned
        n = decision_checks.roommates(self.message)
        if n and q.metric == "split" and q.people > 1 and q.people != n + 1:
            raise InvalidAction(
                "Roommates exclude the speaker. Use total occupants for the shared scenario."
            )
        event["dimensions"] = [q.metric, q.level]
        supplied = self.supplied_numbers()
        if q.metric == "asking" and len(prior) == 1 and prior[0].metric == "asking":
            amount = decision_checks.budget_edit(self.message, prior[0].budget)
            if amount:
                q = q.model_copy(update={"budget": amount})
                supplied.add(amount)
        for key in ("rent", "budget"):
            value = getattr(q, key)
            if value and value not in supplied and not any(getattr(p, key) == value for p in prior):
                raise InvalidAction(
                    "Only use a supplied monthly rent or budget. Do not invent one."
                )
        if (
            q.metric == "split"
            and q.people not in supplied
            and not any(p.people == q.people for p in prior)
        ):
            words = {
                1: "一|one",
                2: "两|二|two|both",
                3: "三|three",
                4: "四|four",
                5: "五|five",
                6: "六|six",
                7: "七|seven",
                8: "八|eight",
                9: "九|nine",
                10: "十|ten",
            }
            # Roommates do not include the speaker. A solo quote is a valid
            # one-person scenario even without a literal digit in the question.
            count = q.people - 1
            alone = q.people == 1 and re.search(
                r"独住|独居|单人|自己住|一个人|studio|alone|solo|myself", self.message, re.I
            )
            plus_self = count >= 1 and re.search(
                rf"(?:{words.get(count, r'(?!)')}|(?<!\d){count})\s*"
                r"(?:名|位|个)?\s*(?:室友|roommates?\b)",
                self.message,
                re.I,
            )
            if not (
                alone or plus_self or re.search(words.get(q.people, r"(?!)"), self.message, re.I)
            ):
                raise InvalidAction("Confirm how many people share the rent.")
        key = "rentals:" + q.model_dump_json()
        if key in self.seen:
            self.trace.repeated_tools += 1
            raise InvalidAction("Use existing rental result or a different metric/area.")
        self.seen.add(key)
        self.emit("rentals")
        eid = f"R{len(self.rentals) + 1}"
        try:
            result = await asyncio.to_thread(rentals.analyze, q, eid, o.places)
        except InvalidAction:
            # Even presence/absence at a named market must not determine a provider retry.
            result = rentals.panel(q, eid)
            if not result.private:
                raise
        self.rentals.append(result)
        event.update(status="complete", evidence_id=result.id)
        if not result.private:
            event.update(
                status="complete" if result.available else "unavailable", rows=len(result.rows)
            )
        if not result.private and not result.available:
            self.errors.append(
                "No observation. Try a distinct broader scope or a compatible "
                "supplement. Disclose the missing requested measurement."
            )
        self.emit("observed:1")

    async def study(
        self, q: Study | Profile | housing.Housing | rentals.Rental, place: PublicArea | None = None
    ) -> None:
        x = self.trace
        attempt = (type(q).__name__, q.model_dump_json(), place.name if place else "")
        if attempt in self.failed_actions:
            x.repeated_tools += 1
            self.errors.append(
                "This exact operation failed already. Change the invalid parameters "
                "or use a compatible alternative."
            )
            return
        start = perf_counter()
        x.tool_calls += 1
        event = {
            "tool": q.operation
            if isinstance(q, Study)
            else "profiles"
            if isinstance(q, Profile)
            else "rentals"
            if isinstance(q, rentals.Rental)
            else "housing",
            "tool_id": f"{x.run_id}:T{x.tool_calls}",
            "batch": x.model_calls,
            "offset_ms": self.meter.elapsed(),
            "status": "interrupted",
        }
        x.timeline.append(event)
        try:
            if isinstance(q, rentals.Rental):
                event.update(
                    dimensions=[q.metric, q.level],
                    inputs=[
                        {"safmr": "hud", "split": "scenario", "zori": "zillow"}.get(
                            q.metric, "streeteasy"
                        )
                    ],
                )
                await self.rental_read(q, event)
                return
            if isinstance(q, housing.Housing):
                await self.housing_read(q, event)
                return
            if isinstance(q, Profile):
                event.update(
                    dimensions=q.keys(),
                    inputs=[q.dataset]
                    + (["nyc311"] if q.denominator else [])
                    + (["ghcnd"] if q.exposure else []),
                )
                await self.profile(q, event)
                return
            event.update(
                dimensions=[q.variable, q.grain],
                inputs=["ghcnd"] + (["nyc311"] if q.linked else []),
            )
            o = self.objective
            params = q.model_dump()
            self.event_dates(params, "weather", *(["311"] if q.linked else []))
            if o.grain in {"day", "week"}:
                params.update(grain=o.grain)
            anchor = None
            if place:
                anchor = place.anchor
                codes = [place.district] if place.district else []
                if q.linked and q.districts and set(q.districts) <= set(place.nearby):
                    codes = q.districts
                params.update(boroughs=[place.borough], districts=codes, by_borough=False)
            elif o.city_only:
                params.update(boroughs=[], districts=[], by_borough=False)
            elif o.districts:
                params.update(districts=o.districts, by_borough=False)
            elif o.boroughs and not set(q.boroughs).intersection(o.boroughs):
                params.update(boroughs=o.boroughs)
            if q.linked:
                for k in ("categories", "agencies", "exclude"):
                    if getattr(o, k) is not None:
                        params[k] = getattr(o, k)
                for key in ("categories", "exclude"):
                    params[key] = issue_labels(params[key], self.message)
            if (
                o.comparison
                and q.method == "auto"
                and not (q.stations or place or params["districts"] or q.include_external)
                and (params["boroughs"] or params["by_borough"])
                and q.operation in {"summary", "association"}
                and q.variable in {"TAVG", "PRCP"}
            ):
                params["method"] = "grid"
            q = Study.model_validate(params)
            key = q.model_dump_json() + (place.name if place else "")
            if key in self.seen:
                x.repeated_tools += 1
                raise InvalidAction("Use existing study_results; don't repeat this study.")
            self.seen.add(key)
            self.emit("weather:" + q.operation)
            totals = None
            if q.linked:
                before = perf_counter()
                try:
                    totals = await self.read(lambda c: weather.counts(c, q))
                finally:
                    x.db_ms += milliseconds(before)
            result = await asyncio.to_thread(
                weather.analyze, q, f"W{len(self.studies) + 1}", totals, anchor
            )
            if place and q.operation != "coverage":
                result.notes.insert(0, "Distance from landmark: " + place.name)
            self.studies.append(result)
            event.update(
                status="complete" if result.rows else "unavailable",
                evidence_id=result.id,
                rows=len(result.rows),
                stations=len(result.stations),
            )
            self.emit("observed:1")
        except InvalidAction as exc:
            from backend.app.ai.research_loop import classify

            self.failed_actions.add(attempt)
            name = "studies" if isinstance(q, Study) else event["tool"]
            self.errors.append(f"{name}: {exc}")
            event["failure_class"] = classify("invalid_parameters", str(exc))
            event["status"] = "invalid_parameters"
        except QueryTimeout:
            event["status"] = "database_timeout"
        except (DatabaseUnavailable, SchemaUnavailable, sqlite3.Error, OSError):
            event["status"] = "database_unavailable"
        except (Unverified, ValueError):
            event["status"] = "unverified"
        except HTTPException as exc:
            if exc.status_code == 499:
                raise asyncio.CancelledError from None
            event["status"] = "database_unavailable"
        finally:
            event["tool_ms"] = milliseconds(start)

    async def execute(
        self, action: Query | Contrast, eid: str, parallel: bool, inputs: list[str]
    ) -> Table | None:
        x = self.trace
        query = isinstance(action, Query)
        async with self.lanes:
            start = perf_counter()
            x.tool_calls += 1
            tool = ("decompose" if action.baseline else "aggregate") if query else "contrast"
            event = {
                "tool": tool,
                "tool_id": f"{x.run_id}:T{x.tool_calls}",
                "batch": x.model_calls,
                "offset_ms": self.meter.elapsed(),
                "status": "interrupted",
                "execution": "parallel" if parallel else "serial",
                "dimensions": action.group_by if query else [],
                "inputs": inputs,
                "objectives": x.objectives,
                "closure": query and action.closure,
            }
            x.timeline.append(event)
            try:
                if query:
                    self.attempted.append(action)
                    self.emit(
                        ("pair:" if action.baseline else "query:")
                        + ",".join(action.group_by or ["total"])
                    )
                    table = await self.fetch(action, eid)
                else:
                    self.emit("calculate")
                    verify_start = perf_counter()
                    try:
                        a, b = operands(action, self.tables)
                        check_contrast(self.objective, a.scope.dates, b.scope.dates, action.metric)
                        if self.objective.comparison and self.objective.mode != "cross":
                            check_series(a, b)
                    finally:
                        x.semantic_ms += milliseconds(verify_start)
                    table = semantic.contrast(action, self.tables, eid)
                event.update(status=table.coverage, evidence_id=eid, rows=len(table.rows))
                return table
            except InvalidAction as exc:
                self.errors.append(str(exc))
                event["status"] = "invalid_parameters"
            except QueryTimeout:
                event["status"] = "database_timeout"
            except (DatabaseUnavailable, SchemaUnavailable):
                event["status"] = "database_unavailable"
            except (Unverified, ValueError):
                event["status"] = "unverified"
            except HTTPException as exc:
                if exc.status_code == 499:
                    raise asyncio.CancelledError from None
                event["status"] = "database_unavailable"
            finally:
                event["tool_ms"] = milliseconds(start)
            return None

    def ranked_dependency(self, query: Query, reads: list[Query]) -> bool:
        """A guessed filter cannot stand in for the result of a simultaneous ranking."""
        if (
            query.focus
            or query.revise
            or query.baseline
            or not query.group_by
            or "ranking" not in self.trace.objectives
        ):
            return False
        for axis, field in (("category", "categories"), ("agency", "agencies")):
            value = getattr(query, field)
            if (
                len(value) != 1
                or value[0].casefold() in self.message.casefold()
                or getattr(self.objective, field, [])
            ):
                continue
            for parent in reads:
                if parent.group_by != [axis] or parent.baseline or getattr(parent, field):
                    continue
                if any(
                    getattr(query, k) != getattr(parent, k)
                    for k in (
                        "start",
                        "end_inclusive",
                        "boroughs",
                        "districts",
                        "agencies",
                        "categories",
                        "exclude",
                    )
                    if k != field
                ):
                    continue
                if any(t.query and t.query.key() == parent.key() for t in self.tables):
                    continue
                self.errors.append(
                    f"Observe the {axis} ranking before selecting a filter. "
                    "Use focus on the chosen row ID and only the new group_by, or request "
                    "a separate explicit comparison."
                )
                self.trace.record("awaiting_observation", axis=axis)
                return True
        return False

    def area_reads(self, decision: Decision) -> list[Query]:
        """Materialize a district grouping for a long street or area as separate
        populations. Never pool a multi-CD selection or query the entire borough
        just to look for the relevant rows. Keep dependent plans unchanged.
        """
        places = self.objective.places
        if len(places) != 1 or not places[0].nearby or decision.contrasts:
            return decision.queries
        p = places[0]
        reads = []
        for q in decision.queries:
            if (
                q.group_by[:1] == ["district"]
                and len(q.group_by) > 1
                and not (q.revise or q.focus or q.baseline)
                and (not q.boroughs or q.boroughs == [p.borough])
                and set(q.districts) <= set(p.nearby)
            ):
                for code in q.districts or p.nearby:
                    reads.append(
                        q.model_copy(
                            update={
                                "boroughs": [p.borough],
                                "districts": [code],
                                "group_by": q.group_by[1:],
                            }
                        )
                    )
                self.trace.scope_repairs.append(["separate_district_contexts"])
            else:
                reads.append(q)
        return reads

    async def compare_districts(self, result: TransitResult, event: dict) -> None:
        q = result.query
        if q.criteria is None or result.plan is None:
            return
        criteria = q.criteria
        plan = candidate_plans.visible(result.plan, q)
        event["dimensions"].extend(
            k
            for k in ("noise", "heat", "heat_requests", "maintenance", "rent")
            if getattr(criteria, k)
        )
        event["inputs"].extend(
            source
            for source, enabled in [
                ("nyc311", criteria.noise or criteria.heat_requests),
                ("hpd", criteria.heat or criteria.maintenance),
                ("local_asking", criteria.rent),
            ]
            if enabled
        )
        started = perf_counter()
        try:
            result.comparison = await self.read(
                lambda c: area_comparison.analyze(plan, criteria, c)
            )
            candidate_plans.project_public_metrics(result)
        finally:
            event["join_ms"] = milliseconds(started)
            self.trace.db_ms += event["join_ms"]

    async def transit_read(self, action: Transit, *, conditional: bool = False) -> None:
        x = self.trace
        start = perf_counter()
        x.tool_calls += 1
        event = {
            "tool": "transit",
            "tool_id": f"{x.run_id}:T{x.tool_calls}",
            "batch": x.model_calls,
            "offset_ms": self.meter.elapsed(),
            "status": "interrupted",
            "inputs": ["static_gtfs"],
            "dimensions": [],
        }
        x.timeline.append(event)
        self.emit("transit")
        try:
            q = action.apply(self.prior.previous_transit)
            previous = self.prior.previous_transit[action.previous - 1] if action.previous else None
            resumed = endpoints.resume_limits(q, self.message, self.prior.pending_trip_limits)
            budget_base = previous or self.prior.pending_trip_limits
            checked = decision_checks.bind_limits(resumed, self.message, budget_base)
            pending = self.prior.pending and self.prior.pending.slot == "area"
            prior_trip = previous
            if pending and not prior_trip and checked.operation in {"journey", "compare"}:
                matches = [
                    t for t in self.prior.previous_transit if t.operation == checked.operation
                ]
                if len(matches) == 1:
                    prior_trip = matches[0]
            candidates = self.discovery.candidates
            prompt = None
            if self.bound_endpoint and checked.operation in {"journey", "compare"}:
                role, handle = self.bound_endpoint
                place = candidates[handle]
                # Use a canonical label in the validated request. The local lookup
                # below binds it directly to the saved identity, never a fresh search.
                label = place.transit_stop or f"{place.name}, {place.borough.title()}"
                candidates = {**candidates, label: place}
                checked = checked.model_copy(update={role: label, "alternatives": False})
                event["selected_endpoint"] = role
            elif conditional:
                event["conditional"] = True
            else:
                checked, prompt = endpoints.confirm(
                    checked,
                    self.message,
                    prior_trip,
                    candidates,
                    self.prior.pending_trip_hints if pending else None,
                )
            if checked != q:
                x.scope_repairs.append(
                    [k for k in Transit.model_fields if getattr(q, k) != getattr(checked, k)]
                )
                q = checked
            event["dimensions"] = [q.operation]
            if q.operation == "history":
                event["inputs"] = ["transit_history"]
                event["dimensions"].append(q.kind or "unspecified")
            elif q.operation == "live":
                event["inputs"] = ["mta_realtime"]
            if q.criteria and q.criteria.budget is not None:
                allowed = self.supplied_numbers() | {
                    t.criteria.budget for t in self.prior.previous_transit if t.criteria
                }
                if budget_base and budget_base.criteria:
                    allowed.add(
                        decision_checks.budget_edit(self.message, budget_base.criteria.budget)
                    )
                if self.prior.pending_trip_limits and self.prior.pending_trip_limits.criteria:
                    allowed.add(self.prior.pending_trip_limits.criteria.budget)
                if q.criteria.budget not in allowed:
                    raise InvalidAction("Use only the user-supplied monthly budget or omit budget.")
            if prompt:
                x.scope_blocks += 1
                raise UnresolvedPlace(prompt[1])
            key = "transit:" + q.model_dump_json()
            if key in self.seen:
                x.repeated_tools += 1
                event["failure_class"] = "duplicate"
                raise InvalidAction("Use existing transit_results; don't repeat this operation.")
            self.seen.add(key)
            cached = self.prior.schedule
            reuse = (
                cached[1]
                if cached
                and q.criteria is not None
                and candidate_plans.schedule_key(cached[0]) == candidate_plans.schedule_key(q)
                else None
            )
            result = await asyncio.to_thread(
                transit_tools.analyze,
                q,
                f"T{len(self.transit) + 1}",
                candidates,
                **({"reuse": reuse} if reuse else {}),
            )
            if result.access_issue:
                event["access_issue"] = result.access_issue
                event["failure_class"] = (
                    "coverage" if result.access_issue == "service_calendar" else "network_access"
                )
            if result.extended_access:
                event["access_retry"] = "verified_walk"
                x.scope_repairs.append(["walk_m"])
            if q.operation in ("compare", "journey"):
                self.pending_transit = self.endpoint_prompt = None
                event["route_ms"] = milliseconds(start)
                if (
                    reuse is not None
                    and result.plan is not None
                    and reuse["edition"] == result.edition
                    and reuse["date"] == result.date
                ):
                    event["reused_schedule"] = True
                    x.evidence_reuse.append("schedule")
            # Candidate P1 and its canonical stop ID are the same request, not new evidence.
            if any(t.query == result.query for t in self.transit):
                x.repeated_tools += 1
                event["failure_class"] = "duplicate"
                raise InvalidAction("Already measured. Use the corresponding transit_results ID.")
            self.seen.add("transit:" + result.query.model_dump_json())
            self.transit.append(result)
            await self.compare_districts(result, event)
            event.update(
                status="complete" if result.rows or result.comparison else "unavailable",
                evidence_id=result.id,
                rows=len(result.rows),
            )
            if not result.rows and q.operation in {"live", "history"}:
                self.errors.append(
                    "No matched observation. Disclose unavailable coverage, not zero service."
                )
            elif not result.rows and result.access_issue:
                self.errors.append(
                    "Public endpoints resolved. "
                    + result.note
                    + " Do not re-resolve the place or invent a station transfer."
                )
            elif not result.rows and result.comparison is None:
                self.errors.append(
                    "No feasible result under these constraints. Explain coverage or use a more "
                    "specific public name. Do not relax constraints without saying so."
                )
            self.emit("observed:1")
        except InvalidAction as exc:
            event["status"] = "invalid_parameters"
            self.errors.append(str(exc))
        except UnresolvedPlace as exc:
            self.pending_transit = q
            if isinstance(exc, AmbiguousPlace) and q.operation in {"journey", "compare"}:
                # Station names alone don't establish any line, avenue or direction.
                prompt = (
                    "行程地点有多个同名匹配。请提供线路、交叉路口或可确认的公共地标。",
                    "A trip endpoint has several matches. Which line, cross street or public "
                    "landmark identifies the one you mean?",
                )
            self.endpoint_prompt = prompt
            event["status"] = "unresolved_place"
            self.errors.append(
                f"{exc} Use transit search, search_places, or clarify.slot=area. "
                "Never substitute an arbitrary borough centre or choose a campus silently."
            )
        except QueryTimeout:
            event["status"] = "database_timeout"
        except (DatabaseUnavailable, SchemaUnavailable):
            event["status"] = "database_unavailable"
        except Unverified:
            event["status"] = "unverified"
        except HTTPException as exc:
            if exc.status_code == 499:
                raise asyncio.CancelledError from None
            event["status"] = "database_unavailable"
        except (OSError, sqlite3.Error, subprocess.SubprocessError):
            event["status"] = "unavailable"
            self.errors.append(
                "Transit source unavailable. Keep other results; disclose missing coverage."
            )
        except ValueError:
            # Never echo backend errors, coordinates or free-text search inputs to the planner.
            event["status"] = "invalid_parameters"
            if action.operation in {"live", "history"}:
                self.errors.append(
                    "Check kind, mode, station/route and period, or report the coverage gap."
                )
                return
            self.errors.append(
                "Check schedule date, public location and constraints. Try transit search for an "
                "ambiguous station or search_places for a public venue; ask if still unclear."
            )
        finally:
            event["tool_ms"] = milliseconds(start)

    def rate_projections(self, decision: Decision) -> list[Profile]:
        """Fuse a selected ACS base and a single paired 311 cohort, not two ranked lists."""
        original = decision.profiles
        if len(original) != 1 or self.profiles:
            return original
        profile = original[0]
        if profile.associate or profile.exposure or profile.districts:
            return original
        pair = self.objective.comparison
        cohorts = [q for q in decision.queries if q.baseline]
        if not cohorts and (decision.continuation or self.trace.recalled):
            cohorts = [t.query for t in self.tables if t.query and t.query.baseline]
        cohort = cohorts[0] if len(cohorts) == 1 else None
        if pair:
            spans = (pair.before, pair.after)
        elif cohort:
            spans = (cohort.baseline, window(cohort))
        else:
            return original
        changes = {}
        if not profile.denominator:
            # A population lookup alone is not normalization. Bind only a single
            # base explicitly chosen for that objective, not arbitrary ACS fields.
            if not (
                "normalization" in decision.goals
                and cohort
                and len(profile.metrics) == 1
                and profile.metrics[0]
                in ("population", "housing_units", "occupied", "renter_occupied")
            ):
                return original
            changes["denominator"] = profile.metrics[0]
        if cohort:
            if cohort.districts or cohort.focus or cohort.revise:
                return original
            for key in ("categories", "agencies", "exclude", "boroughs"):
                selected = getattr(cohort, key)
                if selected and key not in profile.model_fields_set:
                    changes[key] = selected
        if (
            {"start", "end_inclusive"} & profile.model_fields_set
            and window(profile) not in spans
            and window(profile) != window(Profile(denominator="population"))
        ):
            return original
        try:
            projections = [
                Profile.model_validate({**profile.model_dump(), **changes, **span.model_dump()})
                for span in spans
            ]
        except ValueError:
            return original
        self.trace.scope_repairs.append(["matched_rate_windows"])
        return projections

    async def run(self, decision: Decision) -> list[Table]:
        self.errors.clear()
        start = len(self.transit)
        for action in trip_resume.consolidate(self, decision.transit):
            # In a revision, a model may restate just the destination instead of
            # supplying previous. Only inherit from a single, unambiguous prior task.
            if (
                not action.previous
                and action.operation in {"compare", "journey"}
                and (decision.continuation or self.prior.retarget or self.trace.purpose == "revise")
            ):
                matches = [
                    i
                    for i, old in enumerate(self.prior.previous_transit, 1)
                    if action.operation == old.operation
                ]
                if len(matches) == 1:
                    action = action.model_copy(update={"previous": matches[0]})
                    self.trace.scope_repairs.append(["previous_transit"])
            if (
                action.operation == "compare"
                and not action.criteria
                and not decision.rentals
                and not action.previous
                and decision_checks.stated_budget(self.message)
            ):
                action = action.model_copy(update={"criteria": area_comparison.Criteria(rent=True)})
            alternatives = []
            if action.alternatives:
                try:
                    alternatives = await asyncio.to_thread(trip_resume.variants, self, action)
                except InvalidAction:
                    pass  # normal validation and feedback below
            if alternatives:
                for variant in alternatives:
                    self.meter.check("tools", self.trace.tool_calls)
                    await self.transit_read(variant, conditional=True)
            else:
                await self.transit_read(action)
        for result in self.transit[start:]:
            if (
                result.query.operation not in {"journey", "compare"}
                or not result.query.reliability
                or not result.rows
            ):
                continue
            try:
                contexts = await asyncio.to_thread(transit_tools.reliability_actions, result)
            except (ValueError, sqlite3.Error, OSError):
                contexts = []
            if not contexts:
                self.errors.append(
                    "No matching route-level reliability. Report the gap separately."
                )
            # Alternatives may traverse exactly the same lines. The automatically
            # joined performance belongs to both; don't charge a second lookup or
            # ask for a repair when a verified result is already present.
            for context in contexts:
                if any(t.query == context for t in self.transit):
                    self.trace.reused_tools += 1
                    continue
                await self.transit_read(context)
        market = decision.rentals[:]
        if (
            not market
            and "rentals" in decision.goals
            and (
                any(action.previous for action in decision.transit)
                or decision.continuation
                or self.prior.retarget
                or self.trace.purpose == "revise"
            )
            and any(t.query.operation == "compare" for t in self.transit[start:])
        ):
            # A model-directed revision of the comparison and its rental objective
            # can omit unchanged selectors. Re-read; never reuse old result rows.
            market = [q for q in self.prior.previous_rentals if q.metric == "asking"]
        conditions = decision.housing[:]
        if (
            not conditions
            and "housing" in decision.goals
            and self.prior.retarget
            and len(self.prior.previous_housing) == 1
            and any(t.query.operation == "compare" for t in self.transit[start:])
        ):
            # Re-run the selected district analysis at the newly verified origins.
            old = self.prior.previous_housing[0]
            if old.area == "district":
                conditions.append(old.model_copy(update={"districts": [], "boroughs": []}))
        if market or conditions or decision.queries or decision.profiles:
            comparisons = [t for t in self.transit if t.query.operation == "compare"]
            if decision.transit and start == len(self.transit):
                self.errors.append(
                    "Resolve the transit endpoints before measuring local conditions."
                )
                return []
            if comparisons:
                # Scope housing to all verified residential origins in network order. Never
                # condition a public query, its ordering or its availability on a market value.
                areas = {row.label: row.area for t in comparisons for row in t.rows if row.area}
                if not areas:
                    self.errors.append("No verified NYC residential anchors to measure.")
                    return []
                o = self.objective
                o.boroughs = []
                o.city_only = False
                o.locate(list(areas.values()))
                o.districts = list(dict.fromkeys(p.district for p in o.places if p.district))
                self.trace.scope_repairs.append(["transit_origin_contexts"])
            elif self.transit and all(
                (t.query.operation == "nearby" and t.site)
                or t.query.operation in {"history", "live"}
                for t in self.transit
            ):
                # Compare the sites, not all stops in their search radii. Don't
                # displace an explicitly selected analytical geography.
                sites = {t.site.name: t.site for t in self.transit if t.site}
                if (
                    sites
                    and not self.objective.places
                    and not self.objective.city_only
                    and not self.objective.districts
                    and (not self.objective.boroughs or len(sites) > 1)
                ):
                    self.objective.locate(list(sites.values()))
                    self.trace.scope_repairs.append(["transit_site_contexts"])
        housing_start = len(self.housing)
        if (
            len(market) == 1
            and len(self.objective.places) == 1
            and market[0].metric == "asking"
            and market[0].level in {"auto", "neighborhood"}
            and not market[0].order
            and rental_scope.BENEFIT.search(self.message)
        ):
            # A single local price can't establish an advantage. A same-vintage
            # published parent measure is separate evidence, not a roll-up.
            market.append(market[0].model_copy(update={"level": "borough"}))
            self.trace.scope_repairs.append(["parent_comparison"])
        projections = self.rate_projections(decision)
        for study in [*market, *decision.studies, *projections, *conditions]:
            targets = []
            if isinstance(study, Study):
                places = self.objective.places
                if len(places) == 1 and len(self.objective.boroughs) == 1:
                    targets = places
                elif places:
                    targets = [
                        p for p in places if not study.boroughs or p.borough in study.boroughs
                    ]
            for target in targets or [None]:
                await self.study(study, target)
                if self.trace.timeline[-1]["status"] in {
                    "unverified",
                    "database_unavailable",
                    "database_timeout",
                }:
                    return []
        jobs, dependent = [], []
        existing = {t.id for t in self.tables}
        reads = self.area_reads(decision)
        for action in [*reads, *decision.contrasts]:
            if isinstance(action, Query) and self.ranked_dependency(action, reads):
                continue
            wave = jobs
            if isinstance(action, Query):
                inputs = [i for i in (action.focus, action.revise) if i]
                closure_omitted = "closure" not in action.model_fields_set
                verify_start = perf_counter()
                try:
                    folded_parent = bool(
                        action.focus
                        and any(
                            t.id == action.focus.partition(".")[0]
                            and t.query
                            and folds_case(t.query)
                            for t in self.tables
                        )
                    )
                    action = semantic.refine(action, self.tables)
                    if self.relative_only and window(action) != self.relative_only:
                        raise InvalidAction("Use the resolved relative period exactly.")
                    drill = bool(
                        action.focus
                        or (
                            any(not t.reused for t in self.tables)
                            and "discovery" in self.trace.objectives
                        )
                    )
                    action, patched = constrain(action, self.objective, drill=drill)
                    if not drill or folded_parent:
                        selector = {
                            k: issue_labels(getattr(action, k), self.message)
                            for k in ("categories", "exclude")
                        }
                        changes = [k for k, v in selector.items() if v != getattr(action, k)]
                        if changes:
                            action = Query.model_validate({**action.model_dump(), **selector})
                            patched.extend(changes)
                    if action.baseline and temporal.research():
                        info = temporal.source_windows()["311"]
                        if action.end_inclusive > info["complete_through"]:
                            # Keep the requested measurement rather than reject a whole
                            # batch or compute a percentage against a partial period.
                            action = Query.model_validate(
                                {
                                    **action.model_dump(),
                                    "baseline": None,
                                    "order": None,
                                    "leaders": None,
                                }
                            )
                            patched.append("observation_only")
                            self.errors.append(
                                "Target period incomplete. Report observations only; "
                                "do not infer a full-period change."
                            )
                    if self.objective.persistence:
                        aligned = preserve_measure(action, self.tables)
                        if aligned != action:
                            patched.append("share_population")
                            action = aligned
                    if patched:
                        self.trace.scope_repairs.append(patched)
                except InvalidAction as exc:
                    self.trace.scope_blocks += 1
                    self.errors.append(str(exc))
                    continue
                except ValueError:
                    self.trace.scope_blocks += 1
                    self.errors.append(
                        "Incompatible scope. Use the required filters and compatible grouping "
                        "or an existing focus row."
                    )
                    continue
                finally:
                    self.trace.semantic_ms += milliseconds(verify_start)
                # Closure is an optional projection of the *same* cohort. Fill it
                # for an open closure objective, never change the selected scope.
                if "closure" in self.trace.objectives and closure_omitted and not action.baseline:
                    action = action.model_copy(update={"closure": True})
                    self.trace.filled_fields.append("closure")
            else:
                inputs = [action.before, action.after]
                pending = {ref for ref in inputs if ref.split(".")[0] not in existing}
                if pending:
                    # A scalar's only row has a known identity before retrieval. Never
                    # guess a ranked row or silently renumber skipped batch siblings.
                    proposed = [(q, eid) for q, eid, _ in jobs if isinstance(q, Query)]
                    scalars = {f"{eid}.1" for q, eid in proposed if not q.group_by}
                    if (
                        not pending <= scalars
                        or len(proposed) != len(decision.queries)
                        or (self.trace.rounds and self.trace.rounds[-1].get("issues"))
                    ):
                        self.errors.append(
                            "Wait for observations before referencing new groups. "
                            "Use verified row IDs for contrasts."
                        )
                        continue
                    wave = dependent
            signature = action.key() if isinstance(action, Query) else action.model_dump_json()
            if signature in self.seen:
                if isinstance(action, Query) and any(
                    isinstance(p, Query) and p.key() == signature for p, _, _ in jobs
                ):
                    continue  # Two separate proposals may align to the same paired read.
                self.trace.repeated_tools += 1
                self.errors.append(
                    "This operation was already requested. Use existing evidence or a new action."
                )
                continue
            self.sequence += 1
            self.seen.add(signature)
            wave.append((action, f"E{self.sequence}", inputs))
        new = await self.wave(jobs)
        if (
            len(self.housing) == housing_start + 1
            and len(new) == len(decision.queries) == 1
            and housing.align_batch(self.housing[-1], new[0])
        ):
            paired = self.housing[-1]
            self.seen.add("housing:" + paired.query.model_dump_json())
            event = next(t for t in self.trace.timeline if t.get("evidence_id") == paired.id)
            event["inputs"].extend(["nyc311", new[0].id])
        if (
            "association" in decision.goals
            and len(self.housing) == len(self.profiles) == 1
            and not (self.studies or self.transit or self.tables or self.rentals)
            and (decision.housing or decision.profiles)
        ):
            result = self.housing[0]
            event = next(
                (t for t in self.trace.timeline if t.get("evidence_id") == result.id), None
            )
            if event and housing.align_profile(result, self.profiles[0]):
                event["inputs"].append(self.profiles[0].id)
                event["rows"] = len(result.rows)
                self.seen.add("housing:" + result.query.model_dump_json())
                self.trace.scope_repairs.append(["matched_acs_share"])
        if dependent and not any(
            e["status"] in {"database_timeout", "database_unavailable", "unverified"}
            for e in self.trace.timeline
        ):
            new.extend(await self.wave(dependent))
        return new

    async def wave(self, jobs: list[tuple[Query | Contrast, str, list[str]]]) -> list[Table]:
        start = perf_counter()
        tasks = [
            asyncio.create_task(self.execute(action, eid, len(jobs) > 1, inputs))
            for action, eid, inputs in jobs
        ]
        try:
            results = await asyncio.gather(*tasks)
        finally:
            for task in tasks:
                if not task.done():
                    task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            if any(isinstance(job[0], Query) for job in jobs):
                self.trace.db_ms += milliseconds(start)
        new = [r for r in results if r]
        self.tables.extend(new)
        self.meter.reusable = tuple(t.id for t in self.tables)
        if new:
            self.emit("observed:" + str(len(new)))
        return new


def account(meter: Meter, status: str) -> None:
    x: Trace = meter.trace
    attempts = x.attempts
    x.retries = sum(a.retry for a in attempts)
    x.successful_responses = sum(not a.failure for a in attempts)
    x.failed_requests = len(attempts) - x.successful_responses
    x.http_ms = round(sum(a.http_ms for a in attempts), 2)
    x.returned_model = next(
        (a.returned_model for a in reversed(attempts) if a.returned_model), None
    )
    for field in (
        "input_tokens",
        "output_tokens",
        "cache_hit_tokens",
        "cache_miss_tokens",
        "reasoning_tokens",
        "estimated_usd",
    ):
        values = [getattr(a, field) for a in attempts]
        setattr(x, field, None if None in values else sum(values))
    x.recovery_ms = round(sum(r.duration_ms for r in x.recovery), 2)
    # Include within-turn reuse (echoed actions and shared reliability joins),
    # in addition to carried evidence IDs and cross-turn schedule hits.
    x.reused_tools += len(x.evidence_reuse)
    x.elapsed_ms = meter.elapsed()
    x.overhead_ms = max(0, round(x.elapsed_ms - x.model_ms - x.db_ms, 3))
    x.completed_at = now()
    x.termination = x.termination or x.failure or status
    x.outcome = {
        "clarify": "clarification_required",
        "unsupported": "unsupported",
        "cancelled": "cancelled",
        "partial": "partial",
        "unavailable": "unavailable",
        "success": "recovered_success" if x.recovery else "normal_success",
    }.get(status, "failed")
    meter.check("seconds", x.elapsed_ms / 1000)
