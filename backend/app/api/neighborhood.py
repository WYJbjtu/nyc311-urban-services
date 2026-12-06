"""Mounted only on the separately launched local review origin."""

import asyncio
from collections.abc import Callable
from threading import Lock
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request
from sqlalchemy import Connection
from starlette.concurrency import run_in_threadpool

from backend.app.api.v1 import DB, unique_parameters
from backend.app.db.reader import Reader
from backend.app.schemas.neighborhood import (
    AreaDetail,
    AreaMap,
    AreaWindow,
    Boundaries,
    TractContext,
)
from backend.app.schemas.query import Parameters
from backend.app.services import neighborhood

router = APIRouter(prefix="/api/v1/neighborhood", dependencies=[Depends(unique_parameters)])
Window = Annotated[AreaWindow, Query()]


async def read(request: Request, db: Reader, work: Callable[[Connection], dict]) -> dict:
    # Never cancel a connection after checkout has returned it to another reader.
    lock = Lock()
    active = None
    stopped = False

    def worker() -> dict:
        nonlocal active
        with db.snapshot() as c:
            with lock:
                if stopped:
                    raise HTTPException(499, "client_disconnected")
                active = c.connection.driver_connection
            try:
                return work(c)
            finally:
                with lock:
                    active = None

    def cancel() -> None:
        nonlocal stopped
        with lock:
            stopped = True
            if active is not None:
                active.cancel()

    task = asyncio.create_task(run_in_threadpool(worker))
    try:
        while not task.done():
            await asyncio.wait([task], timeout=0.1)
            if not task.done() and await request.is_disconnected():
                raise HTTPException(499, "client_disconnected")
        return task.result()
    finally:
        if not task.done():
            try:
                await asyncio.to_thread(cancel)
            finally:
                await asyncio.gather(task, return_exceptions=True)


@router.get("/boundaries", response_model=Boundaries)
async def boundaries(request: Request, db: DB, query: Annotated[Parameters, Query()]) -> dict:
    return await read(request, db, neighborhood.boundaries)


@router.get("/areas", response_model=AreaMap)
async def areas(request: Request, db: DB, query: Window) -> dict:
    return await read(request, db, lambda c: neighborhood.areas(c, query))


@router.get("/areas/{code}", response_model=AreaDetail)
async def detail(
    code: Annotated[str, Path(pattern=r"^[A-Z]{2}[0-9]{4}$")],
    request: Request,
    db: DB,
    query: Window,
) -> dict:
    return await read(request, db, lambda c: neighborhood.detail(c, query, code))


@router.get("/tract-context", response_model=TractContext)
async def tracts(request: Request, db: DB, query: Window) -> dict:
    return await read(request, db, lambda c: neighborhood.context(c, query))
