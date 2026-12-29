"""Private CityQuery lifecycle and recovery commands."""

import argparse
import asyncio
import fcntl
import logging
import os
import sys
from contextlib import suppress

from scripts import local_runtime as rt
from scripts.local_runtime import CONTROL, LOG, Problem, event


def serve() -> None:
    from fastapi import FastAPI, Request, Response
    from starlette.middleware.base import RequestResponseEndpoint

    from scripts.ai_research import research_app
    from scripts.cityquery import start

    def factory() -> FastAPI:
        app = research_app()
        if not app.state.strategy.provider:
            raise Problem("Agent configuration failed.")

        @app.middleware("http")
        async def errors(request: Request, call_next: RequestResponseEndpoint) -> Response:
            try:
                response = await call_next(request)
            except Exception:
                event("Application request failed", logging.ERROR)
                raise
            if response.status_code >= 500:
                event(f"HTTP {response.status_code}", logging.ERROR)
            return response

        return app

    asyncio.run(start(rt.PORT, rt.STATE, factory))


def status() -> int:
    current = rt.owner()
    print(f"Local production · {rt.URL} · checkout {rt.revision()}\nLogs {LOG}")
    result = 1
    if current:
        check = rt.health()
        print(
            f"PID {current['pid']} · revision {current['revision']} · "
            f"source {current['source'][:12]}"
        )
        print(f"Data {current['data']} · DuckDB {current['edition']}")
        if check.get("edition") == current["edition"] and check.get("count") == current.get(
            "count"
        ):
            print(
                f"HTTP + UI + schema ready · {check['count']:,} requests · "
                f"Agent {check['model']} configured"
            )
            result = 0
        else:
            print("Unhealthy:", check.get("error", "edition mismatch"))
        if current["source"] != rt.source() or current.get("frontend") != rt.frontend_source():
            print("Source changed. Use ./restart-local.")
    else:
        from backend.app.local_paths import DATA

        print("Stopped" if rt.port_free() else "Unmanaged listener", f"· data {DATA}")
    try:
        from scripts import local_postgres

        pg = local_postgres.status()
        print(
            f"Optional PostgreSQL {pg['version']} reachable · PostGIS {pg['postgis']} · "
            f"{pg['container']} · {pg['volume']} · 127.0.0.1:{pg['port']} · {pg['revision']}"
        )
    except (OSError, RuntimeError, ValueError) as exc:
        print(
            "Optional PostgreSQL unavailable or unverified.",
            str(exc) if isinstance(exc, RuntimeError) else "",
        )
    return result


def run(args: argparse.Namespace) -> int:
    cmd = args.command
    if cmd == "status":
        return status()
    if cmd == "logs":
        for file in [LOG.with_suffix(".log.1"), LOG]:
            if file.resolve() != file:
                raise Problem("Invalid log path.")
        lines = [
            line
            for file in [LOG.with_suffix(".log.1"), LOG]
            if file.exists()
            for line in file.read_text().splitlines()
            if not args.errors or " ERROR " in line
        ]
        print("\n".join(lines[-60:]) or "No matching local events.")
        return 0
    if cmd in {"restore", "backup", "data"}:
        from scripts.local_backup import manage

        manage(args)
        return 0
    if cmd == "stop":
        rt.shutdown()
        if args.with_postgres:
            from scripts import local_postgres

            local_postgres.stop()
            print("Project PostgreSQL stopped. Volume retained.")
        return 0
    current = rt.owner()
    if cmd != "dev" and not current and not rt.port_free():
        raise Problem(f"Port {rt.PORT} occupied. Inspect ownership. No process was displaced.")
    rt.dependencies()
    from backend.app.local_paths import DATA
    from scripts.local_backup import maintenance

    if not (DATA / "phase2e/311/accepted.json").is_file():
        raise Problem("Missing 311 receipt. Check CITYQUERY_DATA_DIR or ./restore-local.")
    rt.environment()
    if rt.STATE.resolve() != rt.STATE:
        raise Problem("Linked control path.")
    if cmd == "dev":
        rt.inspect_data(DATA)
        os.environ["CITYQUERY_DEV"] = "1"
        os.execv(
            sys.executable,
            [
                sys.executable,
                "-B",
                "-m",
                "uvicorn",
                "scripts.ai_research:development_app",
                "--factory",
                "--host",
                rt.HOST,
                "--port",
                "8000",
                "--no-access-log",
                "--reload",
                "--reload-dir",
                "backend",
                "--reload-dir",
                "scripts",
            ],
        )
    with maintenance(DATA):
        report = rt.inspect_data(DATA)
        if args.with_postgres:
            from scripts import local_postgres

            print("Verified optional PostgreSQL", local_postgres.start()["container"])
        meta = dict(
            edition=report["edition"],
            count=report["count"],
            frontend=rt.frontend_source(),
            catalogue=report["datasets"],
            transit=report["transit"]["edition"],
            history=report["history"]["edition"],
            data=str(DATA),
            revision=rt.revision(),
            source=rt.source(),
            bundle=rt.bundle(),
            model=os.environ["CITYQUERY_AI_MODEL"],
            reasoning=os.getenv("CITYQUERY_AI_REASONING"),
            geosearch=os.getenv("CITYQUERY_AI_GEOSEARCH") == "1",
        )
        if current:
            if cmd == "start" and all(current.get(k) == v for k, v in meta.items()):
                check = rt.health()
                if check.get("edition") != meta["edition"] or check.get("count") != meta["count"]:
                    raise Problem(
                        "Managed listener unhealthy. Run ./restart-local and inspect ./logs-local."
                    )
                print(f"Already healthy · PID {current['pid']} · {rt.URL}")
                return 0
            if cmd == "start":
                raise Problem(
                    "Managed configuration or code changed. Run ./restart-local to apply."
                )
            rt.shutdown()
        rt.launch(meta)
    print(
        f"Local production ready · {rt.URL} · PID {rt.owner()['pid']} · "
        f"{report['count']:,} rows · Agent configured"
    )
    return 0


def main() -> int:
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    for action in ("start", "restart", "stop"):
        subs.add_parser(action).add_argument(
            "--with-postgres",
            action="store_true",
            help="also manage the existing optional course DB",
        )
    subs.add_parser("status")
    subs.add_parser("dev")
    subs.add_parser("logs").add_argument("--errors", action="store_true")
    subs.add_parser("backup").add_argument("--files-only", action="store_true")
    recovery = subs.add_parser("restore")
    recovery.add_argument("key")
    recovery.add_argument("--target")
    recovery.add_argument("--postgres-test", action="store_true")
    data = subs.add_parser("data").add_subparsers(dest="action", required=True)
    data.add_parser("select").add_argument("name")
    migrate = data.add_parser("migrate")
    migrate.add_argument("name")
    migrate.add_argument("--apply", action="store_true")
    if sys.argv[1:] == ["serve"]:
        try:
            serve()
        except BaseException as exc:
            event(f"Server startup or exit failed ({type(exc).__name__})", logging.ERROR)
            return 1
        return 0
    args = parser.parse_args()
    if args.command in {"restore", "stop", "logs"}:
        os.environ["CITYQUERY_DATA_DIR"] = ".local"
    if CONTROL.resolve() != CONTROL or (CONTROL / "lock").resolve() != CONTROL / "lock":
        print("Refusing linked .local control path.", file=sys.stderr)
        return 1
    try:
        CONTROL.mkdir(parents=True, exist_ok=True, mode=0o700)
        with (CONTROL / "lock").open("a") as lock:
            if args.command not in {"status", "logs", "dev"}:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return run(args)
    except Exception as exc:
        if isinstance(exc, BlockingIOError):
            reason = "Another local or maintenance operation is running. Retry when finished."
        elif isinstance(exc, (Problem, RuntimeError)):
            reason = str(exc)
        else:
            reason = (
                f"{type(exc).__name__}. Check paths, free space, manifest and local environment."
            )
        msg = f"{args.command} failed: {reason}"
        print(f"{msg}\nLog: {LOG}", file=sys.stderr)
        with suppress(OSError, Problem):
            event(msg, logging.ERROR)
        return 1


if __name__ == "__main__":
    sys.exit(main())
