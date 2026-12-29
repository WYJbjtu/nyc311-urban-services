"""Foreground local production server and cooperative local stop command (Windows/POSIX)."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import socket
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from fastapi import FastAPI

HOST, PORT = "127.0.0.1", 18731
STATE = Path(__file__).resolve().parents[1] / ".local/cityquery-server"


async def start(port: int, state: Path, factory: Callable[[], FastAPI]) -> None:
    import uvicorn

    active = state / "active"
    # Hold the listener continuously from ownership check through shutdown. No port fallback.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, port))
            listener.listen(128)
        except OSError:
            raise SystemExit(
                f"Cannot bind {HOST}:{port}; inspect ownership, do not displace it."
            ) from None
        server = uvicorn.Server(
            uvicorn.Config(
                factory(),
                host=HOST,
                port=port,
                workers=1,
                proxy_headers=False,
                access_log=False,
                server_header=False,
                limit_concurrency=32,
                timeout_graceful_shutdown=15,
            )
        )
        state.mkdir(mode=0o700, parents=True, exist_ok=True)
        token = uuid4().hex
        stop_request = state / f"stop-{token}"
        new = state / f"active-{token}"
        new.write_text(token, encoding="ascii")
        new.replace(active)

        async def watch() -> None:
            while not stop_request.exists():
                await asyncio.sleep(0.25)
            server.should_exit = True

        watcher = asyncio.create_task(watch())
        try:
            print(
                f"CityQuery: http://{HOST}:{port}/ (Ctrl+C or this launcher's stop command)",
                flush=True,
            )
            await server.serve(sockets=[listener])
        finally:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
            if active.exists() and active.read_text(encoding="ascii") == token:
                active.unlink(missing_ok=True)
            stop_request.unlink(missing_ok=True)


def stop(state: Path) -> None:
    active = state / "active"
    if not active.exists():
        print("No managed CityQuery production instance.")
        return
    token = active.read_text(encoding="ascii")
    if not re.fullmatch("[a-f0-9]{32}", token):
        raise SystemExit("Invalid local control record; refusing to stop anything.")
    flag = state / f"stop-{token}"
    if active.is_symlink() or flag.is_symlink():
        raise SystemExit("Linked local control file.")
    flag.touch(mode=0o600)
    deadline = time.monotonic() + 22
    while time.monotonic() < deadline:
        try:
            if active.read_text(encoding="ascii") != token:
                break
        except FileNotFoundError:
            break
        time.sleep(0.2)
    else:
        raise SystemExit(
            "No shutdown acknowledgement. Inspect the listener; no process was killed."
        )
    print("CityQuery production instance stopped. Database and development servers unchanged.")


def main(
    *, port: int = PORT, state: Path = STATE, factory: Callable[[], FastAPI] | None = None
) -> None:
    # Only dedicated Python entry points set a profile; there is no HTTP or CLI override.
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("start", "stop"))
    if parser.parse_args().command == "start":
        try:
            if factory is None:
                from backend.app.production import production_app

                factory = production_app
            asyncio.run(start(port, state, factory))
        except KeyboardInterrupt:
            pass
    else:
        stop(state)


if __name__ == "__main__":
    main()
