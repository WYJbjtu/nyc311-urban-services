"""Foreground local production server and cooperative local stop command (Windows/POSIX)."""

import argparse
import asyncio
import os
import re
import socket
import time
from contextlib import suppress
from pathlib import Path
from uuid import uuid4

import uvicorn

from backend.app.production import production_app

HOST, PORT = "127.0.0.1", 18731
STATE = Path(__file__).resolve().parents[1] / ".local/cityquery-server"
ACTIVE = STATE / "active"


async def start() -> None:
    # Hold the listener continuously from ownership check through shutdown. No port fallback.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        if os.name == "nt":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, PORT))
            listener.listen(128)
        except OSError:
            raise SystemExit(
                f"Cannot bind {HOST}:{PORT}; inspect ownership, do not displace it."
            ) from None
        server = uvicorn.Server(
            uvicorn.Config(
                production_app(),
                host=HOST,
                port=PORT,
                workers=1,
                proxy_headers=False,
                access_log=False,
                server_header=False,
                limit_concurrency=32,
                timeout_graceful_shutdown=15,
            )
        )
        STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
        token = uuid4().hex
        stop_request = STATE / f"stop-{token}"
        new = STATE / f"active-{token}"
        new.write_text(token, encoding="ascii")
        new.replace(ACTIVE)

        async def watch() -> None:
            while not stop_request.exists():
                await asyncio.sleep(0.25)
            server.should_exit = True

        watcher = asyncio.create_task(watch())
        try:
            print(
                f"CityQuery: http://{HOST}:{PORT}/ (Ctrl+C or python -m scripts.cityquery stop)",
                flush=True,
            )
            await server.serve(sockets=[listener])
        finally:
            watcher.cancel()
            with suppress(asyncio.CancelledError):
                await watcher
            if ACTIVE.exists() and ACTIVE.read_text(encoding="ascii") == token:
                ACTIVE.unlink(missing_ok=True)
            stop_request.unlink(missing_ok=True)


def stop() -> None:
    if not ACTIVE.exists():
        print("No managed CityQuery production instance.")
        return
    token = ACTIVE.read_text(encoding="ascii")
    if not re.fullmatch("[a-f0-9]{32}", token):
        raise SystemExit("Invalid local control record; refusing to stop anything.")
    flag = STATE / f"stop-{token}"
    flag.touch(mode=0o600)
    deadline = time.monotonic() + 22
    while time.monotonic() < deadline:
        try:
            if ACTIVE.read_text(encoding="ascii") != token:
                break
        except FileNotFoundError:
            break
        time.sleep(0.2)
    else:
        raise SystemExit(
            "No shutdown acknowledgement. Inspect the listener; no process was killed."
        )
    print("CityQuery production instance stopped. Database and development servers unchanged.")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("start", "stop"))
    if parser.parse_args().command == "start":
        try:
            asyncio.run(start())
        except KeyboardInterrupt:
            pass
    else:
        stop()


if __name__ == "__main__":
    main()
