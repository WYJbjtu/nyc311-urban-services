"""Registered exclusively by the research launcher, not a switch on a shared origin."""

import asyncio
import json
import re
from collections.abc import AsyncIterator
from functools import partial

from fastapi import APIRouter, FastAPI, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from backend.app.ai.analyst import Analyst
from backend.app.ai.billing import CAMPAIGN, append
from backend.app.ai.decisions import Ask, Reply
from backend.app.ai.provider import ProviderError, configured_provider
from backend.app.ai.registry import Snapshot
from backend.app.ai.resources import Policy
from backend.app.ai.telemetry import TracedReader
from backend.app.api.reads import read
from backend.app.api.v1 import DB, NoQuery
from backend.app.local_paths import JOURNALS

router = APIRouter(prefix="/api/v1/ai")
MANUAL = CAMPAIGN
LOG = JOURNALS / MANUAL / "runs.jsonl"


def log_trace(trace: dict) -> None:
    try:
        append(LOG, trace)
    except OSError:
        pass  # a failed local diagnostic sink must not invalidate measured results


def register(app: FastAPI) -> None:
    policy = Policy()
    try:
        policy = Policy.configured()
        provider = configured_provider()
        if not hasattr(provider, "decide") or policy.mode != "observe":
            raise ProviderError
    except ProviderError as exc:
        app.state.configuration_error = exc.category
        provider = None  # bad research configuration must not take down the other pages
    app.state.strategy = Analyst(provider, log_trace, policy=policy, campaign_id=MANUAL)
    app.state.ai_slots = asyncio.Semaphore(2)
    app.include_router(router)


@router.get("/capabilities")
def capabilities(request: Request, _: NoQuery) -> dict:
    provider = request.app.state.strategy.provider
    return {
        "model": provider.model if provider else None,
        "provider": getattr(provider, "name", None),
        "reasoning": getattr(provider, "reasoning", None),
        "adaptive": getattr(provider, "adaptive", False),
        "profile": getattr(provider, "profile", None),
        "configuration_error": getattr(request.app.state, "configuration_error", None),
        "resource_policy": request.app.state.strategy.policy.mode,
        "configured": provider is not None,
        "demo": getattr(provider, "name", None) == "deterministic",
    }


async def question_body(request: Request) -> Ask:
    origin = request.headers.get("origin")
    if origin and origin != f"http://{request.headers['host']}":
        raise HTTPException(403, "local_origin_required")
    if request.headers.get("content-type", "").split(";")[0] != "application/json":
        raise HTTPException(415, "json_required")
    body = bytearray()
    try:
        async with asyncio.timeout(3):
            async for chunk in request.stream():
                body.extend(chunk)
                if len(body) > 8192:
                    raise HTTPException(413, "question_too_large")
        return Ask.model_validate_json(body)
    except ValidationError:
        raise HTTPException(422, "invalid_parameters") from None
    except TimeoutError:
        raise HTTPException(408, "body_timeout") from None


@router.post("/chat", response_model=None)
async def chat(request: Request, db: DB, _: NoQuery) -> Reply | StreamingResponse:
    question = await question_body(request)
    slots = request.app.state.ai_slots
    if slots.locked():
        raise HTTPException(503, "assistant_busy")
    # One disconnect reader covers inference as well as the database. Cancellation
    # propagates through HTTPX or the existing connection-owner cleanup in read().
    snapshot: Snapshot = partial(read, None, TracedReader(db.engine))

    # Opaque correlation only. Never include trace IDs in Question or provider messages.
    def local_id(name: str) -> str | None:
        value = request.headers.get("x-cityquery-" + name, "")
        return value if re.fullmatch("[a-f0-9]{32}", value) else None

    strategy = request.app.state.strategy
    session = local_id("session")
    conversation = local_id("conversation")
    if question.parent:
        strategy.memory.get(question.parent, session, conversation)

    def run(emit=lambda _: None) -> asyncio.Task[Reply]:
        return asyncio.create_task(
            strategy.run(
                question, snapshot, session_id=session, conversation_id=conversation, emit=emit
            )
        )

    async def stream() -> AsyncIterator[bytes]:
        # ASGI StreamingResponse owns the disconnect reader. Do not relay model
        # deltas: progress is emitted by local executors and the reply is atomic.
        async with slots:
            queue: asyncio.Queue[str | None] = asyncio.Queue()
            task = run(queue.put_nowait)
            task.add_done_callback(lambda _: queue.put_nowait(None))
            try:
                while (event := await queue.get()) is not None:
                    yield (json.dumps({"progress": event}) + "\n").encode()
                yield (task.result().model_dump_json() + "\n").encode()
            finally:
                if not task.done():
                    task.cancel()
                await asyncio.gather(task, return_exceptions=True)

    if request.headers.get("accept") == "application/x-ndjson":
        return StreamingResponse(
            stream(), media_type="application/x-ndjson", headers={"Cache-Control": "no-store"}
        )

    async with slots:
        task = run()
        # question_body drained the request. Await the actual ASGI disconnect; a
        # zero-wait is_disconnected() probe can miss it behind HTTP middleware.
        disconnect = asyncio.create_task(request.receive())
        try:
            await asyncio.wait({task, disconnect}, return_when=asyncio.FIRST_COMPLETED)
            if not task.done():
                raise HTTPException(499, "client_disconnected")
            return task.result()
        finally:
            for pending in (disconnect, task):
                if not pending.done():
                    pending.cancel()
            await asyncio.gather(disconnect, task, return_exceptions=True)
