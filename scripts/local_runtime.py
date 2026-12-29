"""Linux/WSL control plane for the single research listener."""

import hashlib
import http.client
import json
import logging
import os
import socket
import subprocess
import sys
import time
from contextlib import closing
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
CONTROL = LOCAL / "cityquery"
LOG = CONTROL / "logs/local.log"
RECORD = CONTROL / "instance.json"
STATE = LOCAL / "ai/server"
HOST = "127.0.0.1"
PORT = 18733
URL = f"http://{HOST}:{PORT}/"
FRONT = ROOT / "frontend"


class Problem(Exception):
    """Messages safe to print and store. Never include command output or secrets."""


def event(message: str, level: int = logging.INFO) -> None:
    if LOG.resolve() != LOG:
        raise Problem("Linked log path. Check .local/cityquery.")
    LOG.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    handler = RotatingFileHandler(LOG, maxBytes=512 * 1024, backupCount=3)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    with closing(handler):
        handler.handle(logging.LogRecord("local", level, "", 0, message, (), None))


def write(path: Path, value: dict) -> None:
    temp = path.with_suffix(".new")
    if temp.resolve() != temp or path.resolve() != path:
        raise Problem("Linked control file.")
    temp.write_text(json.dumps(value, sort_keys=True))
    temp.replace(path)


def digest(file: Path) -> str:
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def revision() -> str:
    try:
        return (
            subprocess.check_output(
                ["git", "rev-parse", "--short=12", "HEAD"], stderr=subprocess.DEVNULL
            )
            .decode()
            .strip()
        )
    except (OSError, subprocess.CalledProcessError):
        return "export"


def fingerprint(files: list[Path]) -> str:
    key = hashlib.sha256(b"cityquery-research-v1")
    for path in sorted(files):
        if path.is_file():
            key.update(str(path.relative_to(ROOT)).encode() + b"\0" + digest(path).encode())
    return key.hexdigest()


def source() -> str:
    return fingerprint(
        [ROOT / "uv.lock", ROOT / "pyproject.toml"]
        + list((ROOT / "scripts").glob("*.py"))
        + [p for p in (ROOT / "backend/app").rglob("*") if p.suffix in {".py", ".json", ".cpp"}]
    )


def clean() -> dict[str, str]:
    return {
        name: os.environ[name]
        for name in ("PATH", "HOME", "LANG", "LC_ALL", "TZ")
        if name in os.environ
    } | {"CITYQUERY_RESEARCH": "1"}


def environment() -> None:
    if not os.getenv("DEEPSEEK_API_KEY", "").strip() or os.getenv("CITYQUERY_AI_URL"):
        raise Problem(
            "Configuration missing or invalid. Inherit DEEPSEEK_API_KEY and unset CITYQUERY_AI_URL."
        )
    for key in (
        "NYC311_DB_PASSWORD",
        "NYC311_DB_PORT",
        "NYC311_TEST_DB",
        "DATABASE_URL",
        "CITYQUERY_RECORD_RECOVERY",
        "CITYQUERY_WEATHER_STAGE",
        "CITYQUERY_AI_RESOURCE_LIMITS",
        "CITYQUERY_AI_UI_REQUESTS",
        "CITYQUERY_DEV",
    ):
        os.environ.pop(key, None)
    os.environ.update(
        CITYQUERY_RESEARCH="1",
        CITYQUERY_AI_PROVIDER="deepseek",
        CITYQUERY_AI_APPROVED="deepseek-aggregate-only",
        CITYQUERY_AI_RESOURCE_POLICY="observe",
    )
    os.environ.setdefault("CITYQUERY_AI_GEOSEARCH", "1")
    model = os.environ.setdefault("CITYQUERY_AI_MODEL", "deepseek-flash")
    if model != "adaptive":
        os.environ.setdefault(
            "CITYQUERY_AI_REASONING", "high" if model == "deepseek-v4-pro" else "disabled"
        )
    try:
        from backend.app.ai.provider import configured_provider

        configured_provider()
    except Exception:
        raise Problem(
            "Check the AI model and reasoning settings. Run ./init-local if dependencies changed."
        ) from None


def dependencies() -> None:
    try:
        if sys.version_info[:2] != (3, 12) or not subprocess.check_output(
            ["node", "--version"], env=clean(), stderr=subprocess.DEVNULL
        ).startswith(b"v24."):
            raise Problem("Require Python 3.12 and Node 24. Check the shell and run ./init-local.")
        subprocess.run(
            ["uv", "sync", "--locked", "--check", "--offline"],
            env=clean(),
            check=True,
            capture_output=True,
            timeout=30,
        )
        if (
            not (FRONT / "node_modules/.bin/vite").is_file()
            or not (FRONT / "node_modules/.bin/tsc").is_file()
        ):
            raise FileNotFoundError
        # npm's installed package inventory is separate from the source lock.
        installed = json.loads((FRONT / "node_modules/.package-lock.json").read_bytes())["packages"]
        locked = json.loads((FRONT / "package-lock.json").read_bytes())["packages"]
        if any(
            p not in locked or row.get("version") != locked[p].get("version")
            for p, row in installed.items()
        ):
            raise ValueError
        if any(p and not row.get("optional") and p not in installed for p, row in locked.items()):
            raise ValueError
    except (OSError, KeyError, ValueError, subprocess.SubprocessError):
        raise Problem(
            "Environment differs from lock files. Check uv, npm and run ./init-local."
        ) from None


def frontend_source() -> str:
    return fingerprint(
        [
            FRONT / p
            for p in (
                "index.html",
                "package.json",
                "package-lock.json",
                "vite.config.ts",
                "tsconfig.json",
            )
        ]
        + [p for folder in ("src", "public") for p in (FRONT / folder).rglob("*")]
    )


def bundle() -> str:
    from backend.app.production import DIST, public_bundle

    stamp = CONTROL / "build.json"
    inputs = frontend_source()

    def check() -> dict:
        public_bundle(DIST)
        return {"inputs": inputs, "dist": fingerprint(list(DIST.rglob("*")))}

    if DIST.resolve() != DIST:
        raise Problem("Linked frontend/dist. Inspect the build target.")
    try:
        meta = json.loads(stamp.read_bytes())
        if check() == meta:
            return meta["dist"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    print("Building research frontend from locked dependencies…", flush=True)
    try:
        subprocess.run(
            ["npm", "--prefix", "frontend", "run", "build"],
            env=clean(),
            capture_output=True,
            check=True,
            timeout=300,
        )
        result = check()
    except Exception:
        raise Problem(
            "Frontend build failed. Run CITYQUERY_RESEARCH=1 npm --prefix frontend "
            "run build without credentials."
        ) from None
    write(stamp, result)
    event("Research frontend built and validated")
    return result["dist"]


def inspect_data(data: Path) -> dict:
    if not data.is_dir() or not (data / "phase2e/311/accepted.json").is_file():
        raise Problem(
            "Missing data or 311 receipt. Check CITYQUERY_DATA_DIR or restore a verified backup."
        )
    result = subprocess.run(
        [sys.executable, "-B", "-m", "scripts.local_check"],
        capture_output=True,
        timeout=120,
        env=clean() | {"CITYQUERY_DATA_DIR": str(data)},
    )
    if result.returncode:
        # Only the fixed, non-sensitive stage names from local_check are logged.
        from scripts.local_check import STAGES

        reason = next(
            (
                stage
                for stage in STAGES
                if result.stderr.startswith(f"Data check failed for {stage} (".encode())
            ),
            "schema or data",
        )
        raise Problem(f"Failed {reason}. Run bash scripts/research.sh db and check the edition.")
    return json.loads(result.stdout)


def ticks(pid: int) -> str:
    return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19]


def owner() -> dict | None:
    try:
        record = json.loads(RECORD.read_bytes())
        pid = int(record["pid"])
        proc = Path(f"/proc/{pid}")
        if (
            pid > 0
            and ticks(pid) == record["ticks"]
            and (proc / "cwd").resolve() == ROOT
            and (proc / "cmdline").read_bytes().split(b"\0")[-4:]
            == [b"-m", b"scripts.local_ops", b"serve", b""]
        ):
            return record
    except (OSError, ValueError, IndexError, TypeError, KeyError):
        pass
    return None


def port_free() -> bool:
    with socket.socket() as listener:
        listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((HOST, PORT))
            listener.listen()
        except OSError:
            return False
    return True


def get(path: str) -> dict:
    with closing(http.client.HTTPConnection(HOST, PORT, timeout=3)) as client:
        client.request("GET", path)
        response = client.getresponse()
        if response.status != 200:
            raise ValueError
        body = response.read()
        return json.loads(body) if path != "/" else {"html": b"<html" in body}


def health() -> dict:
    try:
        if get("/health") != {"status": "ok"} or not get("/")["html"]:
            return {"error": "liveness or UI"}
        if get("/api/v1/ready") != {
            "database": "reachable",
            "schema_state": "available",
            "dataset": "loaded",
        }:
            return {"error": "database/schema"}
        dataset = get("/api/v1/dataset")
        agent = get("/api/v1/ai/capabilities")
        if (
            not agent["configured"]
            or agent["provider"] != "deepseek"
            or agent["resource_policy"] != "observe"
        ):
            return {"error": "Agent configuration"}
        return {
            "edition": dataset["coverage"]["version"],
            "count": dataset["accepted_count"],
            "model": agent["model"],
        }
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        return {"error": "HTTP readiness"}


def shutdown() -> None:
    instance = owner()
    if not instance:
        if not port_free():
            raise Problem(f"Unmanaged listener on {PORT}. Inspect its owner. Nothing stopped.")
        print("CityQuery already stopped.")
        return
    if STATE.resolve() != STATE:
        raise Problem("Linked stop directory.")
    from scripts.cityquery import stop

    if (STATE / "active").is_symlink() or not (STATE / "active").is_file():
        raise Problem("No cooperative stop token. Check the managed process.")
    try:
        stop(STATE)
    except SystemExit:
        raise Problem("Invalid token or no shutdown acknowledgement. Inspect owner.") from None
    for _ in range(60):
        if not owner() and port_free():
            event("CityQuery stopped")
            return
        time.sleep(0.1)
    raise Problem("Shutdown not acknowledged. Inspect status and logs.")


def launch(meta: dict) -> None:
    # The foreground launcher binds before publishing its private stop token.
    proc = subprocess.Popen(
        [sys.executable, "-B", "-m", "scripts.local_ops", "serve"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=dict(os.environ, CITYQUERY_DATA_DIR=meta["data"]),
    )
    try:
        write(RECORD, dict(meta, pid=proc.pid, ticks=ticks(proc.pid)))
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and proc.poll() is None:
            time.sleep(0.25)
            if (
                (STATE / "active").is_file()
                and owner()
                and (check := health()).get("edition") == meta["edition"]
                and check.get("count") == meta["count"]
                and proc.poll() is None
            ):
                event("Research HTTP, UI, database and Agent ready")
                return
        raise Problem(
            "Server failed readiness. Inspect ./logs-local and verify data/configuration."
        )
    except BaseException:
        if proc.poll() is None:
            proc.terminate()  # Only the child just created by us.
            proc.wait(timeout=25)
        raise
