"""Run blocking Reader work off the event loop; cancel only while we own the connection."""

import asyncio
from collections.abc import Callable
from threading import Lock

from fastapi import HTTPException, Request
from sqlalchemy import Connection
from starlette.concurrency import run_in_threadpool

from backend.app.db.reader import Reader


async def read[T](request: Request | None, db: Reader, work: Callable[[Connection], T]) -> T:
    lock = Lock()
    active = None
    stopped = False

    def worker() -> T:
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
            if not task.done() and request and await request.is_disconnected():
                raise HTTPException(499, "client_disconnected")
        return task.result()
    finally:
        if not task.done():
            try:
                await asyncio.to_thread(cancel)
            finally:
                await asyncio.gather(task, return_exceptions=True)
