"""Development policy is separate from measurement and accounting. No global spend pool."""

import json
import os
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from time import perf_counter
from typing import Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, PositiveFloat, StrictInt

from backend.app.ai.contracts import Evidence, Execution, Recovery
from backend.app.ai.provider import Call, LiveError


class Limits(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False)
    rounds: StrictInt | None = Field(None, ge=0)
    tools: StrictInt | None = Field(None, ge=0)
    seconds: PositiveFloat | None = None
    # Optional cumulative ceilings are scoped to a named successor campaign only.
    requests: StrictInt | None = Field(None, ge=0)
    nano_usd: StrictInt | None = Field(None, ge=0)


HISTORICAL = Limits(rounds=4, tools=6, seconds=25)


class Policy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    mode: Literal["observe", "shadow", "enforce"] = "observe"
    limits: Limits = Limits()

    @classmethod
    def configured(cls) -> "Policy":
        mode = os.getenv("CITYQUERY_AI_RESOURCE_POLICY", "observe").lower()
        limits = os.getenv("CITYQUERY_AI_RESOURCE_LIMITS")
        try:
            if mode == "enforce" and not limits:
                raise ValueError
            policy = cls(
                mode=mode, limits=Limits.model_validate_json(limits) if limits else HISTORICAL
            )
            if mode == "enforce" and not policy.limits.model_dump(exclude_none=True):
                raise ValueError
            return policy
        except ValueError:
            raise LiveError("resource_configuration") from None

    @property
    def deadline(self) -> float | None:
        return self.limits.seconds if self.mode == "enforce" else None


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds")


def identifier() -> str:
    return uuid4().hex


@dataclass
class Meter:
    trace: Execution
    policy: Policy
    started: float
    repair_note: str | None = None  # Never persisted. Only locally validated filters.
    reusable: tuple[str, ...] = ()

    def failure(self, category: str, stage: str | None = None) -> None:
        if self.trace.original_failure is None:
            self.trace.original_failure = category
            self.trace.failure_stage = stage or self.trace.stage

    def recover(
        self, category: str, strategy: str, *, stage: str | None = None, wait: float = 0
    ) -> Recovery:
        self.failure(category, stage)
        event = Recovery(
            category=category,
            strategy=strategy,
            stage=stage or self.trace.stage,
            offset_ms=self.elapsed(),
            round_number=self.trace.model_calls,
            wait_ms=round(wait * 1000, 3),
            reused_evidence=list(self.reusable),
        )
        self.trace.recovery.append(event)
        return event

    def elapsed(self) -> float:
        return round((perf_counter() - self.started) * 1000, 3)

    def check(self, kind: str, value: float) -> bool:
        """Observe always includes the historical comparison, never admission control."""
        limits = HISTORICAL if self.policy.mode == "observe" else self.policy.limits
        limit = getattr(limits, kind)
        if limit is None or value <= limit:
            return False
        x = self.trace
        if not any(c["kind"] == kind for c in x.crossings):
            at = limit * 1000 if kind == "seconds" else self.elapsed()
            x.crossings.append(
                dict(
                    kind=kind,
                    limit=limit,
                    value=value,
                    offset_ms=at,
                    round=sum(r["offset_ms"] <= at for r in x.rounds) + (kind == "rounds"),
                    tools=sum(t["offset_ms"] <= at for t in x.timeline),
                    attempts=sum(a.offset_ms <= at for a in x.attempts),
                )
            )
        return self.policy.mode == "enforce"


CURRENT: ContextVar[Meter | None] = ContextVar("analytical_meter", default=None)


class Progress:
    """Only compare signatures in memory. Never persist model content or argument blobs."""

    def __init__(self) -> None:
        self.calls: set[str] = set()
        self.facts: set[str] = set()
        self.invalid: set[tuple] = set()
        self.stalled = False

    def repeated(self, calls: list[Call], trace: Execution) -> bool:
        signatures = [
            json.dumps([c.name, c.arguments], sort_keys=True, allow_nan=False) for c in calls
        ]
        trace.repeated_calls += len(signatures) - len(set(signatures) - self.calls)
        repeated = all(sig in self.calls for sig in signatures)
        self.calls.update(signatures)
        return repeated

    def stalled_after(self, batch: list[Evidence], errors: tuple) -> bool:
        if errors and all(e.status == "invalid_parameters" for e in batch):
            if errors in self.invalid:
                return True
            self.invalid.add(errors)
            return False
        facts = {
            e.model_dump_json(include={"tool_name", "status", "scope", "data", "coverage"})
            for e in batch
            if e.status != "invalid_parameters"
        }
        stale = not (facts - self.facts)
        self.facts.update(facts)
        cycle = self.stalled and stale
        self.stalled = stale
        return cycle
