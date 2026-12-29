"""Append-only attempt journal v2. The v1 reservation file is never opened for writing."""

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TextIO

from backend.app.ai.contracts import Attempt
from backend.app.ai.provider import LiveError
from backend.app.ai.resources import CURRENT, Meter, identifier, now
from backend.app.local_paths import JOURNALS

MAX_OUTPUT = 768
# Only the historical comparison uses the old input envelope, not admission in OBSERVE.
REFERENCE_INPUT = 12000
PRICES = {"deepseek-flash": (6, 300, 1200), "deepseek-v4-pro": (44, 1320, 3960)}
PRICING = {
    "version": "deepseek-usd-20261218",
    "provider": "deepseek",
    "source": "https://api-docs.deepseek.com/quick_start/pricing/",
    "checked_utc": "2026-12-18",
    "verification": "official pricing.md; estimates exclude holiday adjustments",
    "currency": "USD",
    "price_order": ["cached_input", "uncached_input", "output"],
    "peak_nano_usd_per_token": PRICES,
    "off_peak_multiplier": 0.5,
    "peak": "Mon-Fri UTC 01:00-04:00 / 06:00-10:00; ignores holiday exceptions",
}
CAMPAIGN = "autonomous" if os.getenv("CITYQUERY_RESEARCH") == "1" else "phase2d"
LEDGER = JOURNALS / CAMPAIGN / "usage-v2.jsonl"


@contextmanager
def locked(path: Path) -> Iterator[TextIO]:
    import fcntl

    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    flags = os.O_APPEND | os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW
    with os.fdopen(os.open(path, flags, 0o600), "a+", encoding="utf8") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield f
        f.flush()
        os.fsync(f.fileno())


def append(path: Path, data: dict) -> None:
    with locked(path) as f:
        f.write(json.dumps(data, allow_nan=False) + "\n")


def entry(meter: Meter, attempt: Attempt, event: str) -> dict:
    x = meter.trace
    return {
        "version": 2,
        "event": event,
        "run_id": x.run_id,
        "session_id": x.session_id,
        "conversation_id": x.conversation_id,
        "turn_id": x.turn_id,
        "campaign_id": x.campaign_id,
        "policy": x.policy,
        "model": x.model,
        **attempt.model_dump(exclude_none=True),
    }


def begin(
    model: str, size: int, retry: bool, *, output: int = MAX_OUTPUT, reasoning: str | None = None
) -> Attempt:
    meter = CURRENT.get()
    if meter is None:
        raise LiveError("missing_meter")
    rates = PRICES.get(model)
    estimate = size + 512
    amount = (max(estimate, REFERENCE_INPUT) * rates[1] + output * rates[2]) if rates else None
    attempt = Attempt(
        request_id=identifier(),
        round_number=meter.trace.model_calls,
        stage=meter.trace.stage,
        started_at=now(),
        offset_ms=meter.elapsed(),
        estimated_input=estimate,
        retry=retry,
        hypothetical_usd=amount / 1e9 if amount is not None else None,
        pricing_version=PRICING["version"],
        reasoning=reasoning,
    )
    policy = meter.policy
    try:
        with locked(LEDGER) as f:
            if policy.mode != "observe" and (
                policy.limits.requests is not None or policy.limits.nano_usd is not None
            ):
                f.seek(0)
                requests = total = 0
                priced = amount is not None
                for line in f:
                    row = json.loads(line)
                    if row["event"] == "start" and row["campaign_id"] == meter.trace.campaign_id:
                        requests += 1
                        if policy.limits.nano_usd is not None:
                            if row.get("hypothetical_usd") is None:
                                priced = False
                            else:
                                total += round(row["hypothetical_usd"] * 1e9)
                if meter.check("requests", requests + 1):
                    raise LiveError("campaign")
                if policy.limits.nano_usd is not None:
                    if not priced and policy.mode == "enforce":
                        raise LiveError("pricing_unknown")
                    if priced and meter.check("nano_usd", total + amount):
                        raise LiveError("campaign")
                    if policy.mode == "enforce":
                        attempt.reserved_usd = amount / 1e9
            f.write(json.dumps(entry(meter, attempt, "start")) + "\n")
    except (OSError, ValueError, TypeError, KeyError):
        raise LiveError("ledger_unavailable") from None
    meter.trace.attempts.append(attempt)
    return attempt


def finish(attempt: Attempt) -> None:
    meter = CURRENT.get()
    if meter is None:
        raise LiveError("missing_meter")
    attempt.ended_ms = meter.elapsed()
    try:
        append(LEDGER, entry(meter, attempt, "finish"))
    except OSError:
        raise LiveError("ledger_unavailable") from None


def record_usage(attempt: Attempt, model: str, usage: dict, at: datetime) -> None:
    utc = at.astimezone(UTC)
    peak = utc.weekday() < 5 and (1 <= utc.hour < 4 or 6 <= utc.hour < 10)
    attempt.tier = "peak" if peak else "off_peak"
    details = usage.get("completion_tokens_details") or {}
    prompt = usage.get("prompt_tokens_details") or {}
    if not isinstance(details, dict) or not isinstance(prompt, dict):
        raise LiveError("malformed_usage")
    cached = prompt.get("cached_tokens")
    for field, value in (
        ("input_tokens", usage.get("prompt_tokens")),
        ("output_tokens", usage.get("completion_tokens")),
        ("cache_hit_tokens", usage.get("prompt_cache_hit_tokens", cached)),
        ("cache_miss_tokens", usage.get("prompt_cache_miss_tokens")),
        ("reasoning_tokens", details.get("reasoning_tokens", usage.get("reasoning_tokens"))),
    ):
        if value is not None and (type(value) is not int or value < 0):
            raise LiveError("malformed_usage")
        setattr(attempt, field, value)
    total, generated = attempt.input_tokens, attempt.output_tokens
    hits, misses = attempt.cache_hit_tokens, attempt.cache_miss_tokens
    # Reasoning is part of completion_tokens, not a second billable output.
    if (cached is not None and (type(cached) is not int or cached != hits)) or (
        generated is not None and (attempt.reasoning_tokens or 0) > generated
    ):
        raise LiveError("malformed_usage")
    if None in (total, generated, hits, misses):
        return
    if hits + misses != total or usage.get("total_tokens", total + generated) != total + generated:
        raise LiveError("malformed_usage")
    if rates := PRICES.get(model):
        hit, miss, output = rates
        attempt.estimated_usd = (hits * hit + misses * miss + generated * output) / (
            1e9 if peak else 2e9
        )
