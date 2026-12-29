"""Optional course archive. Only operate on an existing local Compose container."""

import hashlib
import io
import json
import os
import re
import shutil
import socket
import subprocess
import tarfile
import time
from pathlib import Path
from typing import BinaryIO
from uuid import uuid4

from backend.app.db.migration_target import TEST_DATABASE
from backend.app.db.reader import REVISION

PROJECT = "nyc311-platform"
VOLUME = PROJECT + "_pgdata"
DATA = "/var/lib/postgresql/data"
PORT = 15439
BINDINGS = {"5432/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(PORT)}]}
DB = "nyc311"
USER = "nyc311_local"


def _docker(
    *args: str, timeout: int = 20, source: BinaryIO | None = None, target: BinaryIO | None = None
) -> bytes:
    # Never forward provider keys or DB credentials to the CLI or echo server diagnostics.
    env = {
        name: os.environ[name] for name in ("HOME", "PATH", "XDG_RUNTIME_DIR") if name in os.environ
    }
    try:
        return (
            subprocess.run(
                ["docker", *args],
                check=True,
                env=env,
                timeout=timeout,
                stdin=source or subprocess.DEVNULL,
                stdout=target or subprocess.PIPE,
                stderr=subprocess.DEVNULL,
            ).stdout
            or b""
        )
    except (OSError, subprocess.SubprocessError):
        raise RuntimeError(
            f"Docker {args[0]} failed. Inspect the project container and capacity."
        ) from None


def _owner() -> tuple[str, str, str]:
    if any(k.startswith(("PG", "DOCKER_", "COMPOSE_")) for k in os.environ):
        raise RuntimeError("Unset Docker, Compose and libpq overrides first.")
    endpoint = _docker("context", "inspect", "--format", "{{.Endpoints.docker.Host}}")
    if not endpoint.startswith(b"unix:///"):
        raise RuntimeError("Expected a local Docker context.")
    cid = (
        _docker(
            "ps",
            "-aq",
            "--no-trunc",
            "--filter",
            f"label=com.docker.compose.project={PROJECT}",
            "--filter",
            "label=com.docker.compose.service=db",
        )
        .decode()
        .strip()
    )
    if not re.fullmatch("[a-f0-9]{64}", cid):
        raise RuntimeError("Expected exactly one existing nyc311-platform/db. No creation allowed.")
    label = _docker(
        "volume",
        "inspect",
        "--format",
        '{{index .Labels "com.docker.compose.project"}} '
        '{{index .Labels "com.docker.compose.volume"}} '
        "{{.Driver}} {{len .Options}}",
        VOLUME,
    )
    if label.strip() != b"nyc311-platform pgdata local 0":
        raise RuntimeError("Wrong PostgreSQL volume owner or driver.")
    spec = (
        _docker(
            "inspect",
            "--format",
            "{{.State.Status}} {{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}} "
            "{{.Config.Image}} {{.HostConfig.NetworkMode}} "
            "{{range .Mounts}}{{.Type}} {{.Name}} {{.Destination}} {{end}}"
            "{{json .HostConfig.PortBindings}} {{json .NetworkSettings.Ports}}",
            cid,
        )
        .decode()
        .split()
    )
    if (
        len(spec) != 9
        or not re.fullmatch(r"postgis/postgis:16-3\.7(-alpine|@sha256:[a-f0-9]{64})", spec[2])
        or spec[3:7] != [PROJECT + "_default", "volume", VOLUME, DATA]
        or json.loads(spec[7]) != BINDINGS
        or (spec[0] == "running" and json.loads(spec[8]) != BINDINGS)
    ):
        raise RuntimeError(
            "Unexpected image, network, mount or port. Refusing PostgreSQL operation."
        )
    return cid, spec[0], spec[1]


def _sql(cid: str, sql: str, db: str = DB, *, read: bool = True) -> str:
    if db != DB and not TEST_DATABASE.fullmatch(db):
        raise RuntimeError("Invalid project database.")
    query = "BEGIN READ ONLY;" + sql + ";COMMIT" if read else sql
    return (
        _docker(
            "exec",
            cid,
            "psql",
            "-XqAtw",
            "-v",
            "ON_ERROR_STOP=1",
            "-U",
            USER,
            "-d",
            db,
            "-c",
            query,
            timeout=300,
        )
        .decode()
        .strip()
    )


def _status(cid: str) -> dict:
    info = json.loads(
        _sql(
            cid,
            """
        SELECT json_build_object(
          'version',current_setting('server_version'),
          'postgis',postgis_lib_version(),
          'bytes',pg_database_size(current_database()),
          'revision',(SELECT version_num FROM public.alembic_version),
          'edition',(SELECT dataset FROM cq_spatial.edition WHERE ready),
          'valid',current_database()='nyc311' AND current_user='nyc311_local'
            AND current_setting('data_directory')='/var/lib/postgresql/data'
            AND (SELECT source_key FROM public.data_sources)='nyc-open-data:erm2-nwe9'
            AND EXISTS (SELECT 1 FROM public.service_requests)
            AND EXISTS (SELECT 1 FROM cq_spatial.assignment)
            AND (SELECT count(*)=4 FROM pg_index WHERE indisvalid AND indisready
                AND indrelid='public.service_requests'::regclass
                AND indexrelid IN ('public.ix_requests_position'::regclass,
                'public.ix_requests_created_page'::regclass,'public.service_requests_pkey'::regclass,
                'public.uq_requests_source_external'::regclass))
        )
    """,
        )
    )
    if (
        not info["valid"]
        or not info["edition"]
        or info["revision"] != REVISION
        or not info["version"].startswith("16.")
        or not info["postgis"].startswith("3.7.")
    ):
        raise RuntimeError(
            "Incompatible or empty PostgreSQL archive. Check the schema and edition."
        )
    return dict(info, container=cid[:12], volume=VOLUME, port=PORT)


def _ready() -> str:
    cid, state, health = _owner()
    if (state, health) != ("running", "healthy"):
        raise RuntimeError(f"PostgreSQL is {state}/{health}. Check the project database.")
    return cid


def status() -> dict:
    return _status(_ready())


def start() -> dict:
    cid, state, _ = _owner()
    if state == "exited":
        # Refuse to run an init-capable entrypoint on a missing or empty volume.
        marker = _docker("cp", f"{cid}:{DATA}/PG_VERSION", "-")
        with tarfile.open(fileobj=io.BytesIO(marker)) as archive:
            member = archive.next()
            if member is None or not member.isfile() or member.size != 3:
                raise RuntimeError("Missing PG_VERSION. Refusing automatic initialization.")
            file = archive.extractfile(member)
            if file is None or file.read() != b"16\n":
                raise RuntimeError("Incompatible PostgreSQL data directory.")
        try:
            with socket.socket() as sock:
                sock.bind(("127.0.0.1", PORT))
        except OSError:
            raise RuntimeError(f"Cannot bind 127.0.0.1:{PORT}. Check port ownership.") from None
        _docker("start", cid)
    elif state != "running":
        raise RuntimeError("Unexpected PostgreSQL container state.")
    for _ in range(60):
        current, state, health = _owner()
        if current != cid or state != "running":
            raise RuntimeError("PostgreSQL container changed during startup.")
        if health == "healthy":
            return _status(cid)
        time.sleep(1)
    raise RuntimeError("PostgreSQL readiness timed out.")


def stop() -> None:
    cid, state, health = _owner()
    if state == "exited":
        return
    if (state, health) != ("running", "healthy"):
        raise RuntimeError("Refusing to stop an unverified PostgreSQL instance.")
    _status(cid)
    if (
        _sql(
            cid,
            "SELECT count(*) FROM pg_stat_activity WHERE pid<>pg_backend_pid() "
            "AND backend_type='client backend'",
        )
        != "0"
    ):
        raise RuntimeError("Other database clients connected. Leaving PostgreSQL running.")
    _docker("stop", "--timeout", "-1", cid, timeout=90)


TABLES = (
    "public.data_sources",
    "public.agencies",
    "public.categories",
    "public.service_requests",
    "cq_spatial.edition",
    "cq_spatial.area",
    "cq_spatial.assignment",
    "etl_v2.parts",
    "etl_v2.raw_rows",
    "etl_v2.decisions",
    "etl_v2.failures",
)


def _snapshot(cid: str, db: str) -> dict:
    counts = ",".join(f"'{t}',(SELECT count(*) FROM {t})" for t in TABLES)
    summary = json.loads(
        _sql(
            cid,
            f"""
        SELECT json_build_object(
          'revision',(SELECT version_num FROM public.alembic_version),
          'edition',(SELECT dataset FROM cq_spatial.edition WHERE ready),
          'extensions',(SELECT json_object_agg(extname,extversion) FROM pg_extension),
          'rows',json_build_object({counts}),
          'sample',(SELECT json_build_array(count(*),count(position),count(closed_at))
                    FROM public.service_requests
                    WHERE created_at>='2025-01-01' AND created_at<'2025-02-01'),
          'schema',(SELECT json_agg(record ORDER BY record COLLATE "C") FROM (
             SELECT json_build_array(table_schema,table_name,ordinal_position,column_name,
                    udt_name,is_nullable,is_identity,column_default)::text AS record
             FROM information_schema.columns WHERE table_schema IN ('public','cq_spatial','etl_v2')
             UNION ALL
             SELECT indexdef FROM pg_indexes WHERE schemaname IN ('public','cq_spatial','etl_v2')
             UNION ALL
             SELECT conrelid::regclass::text||':'||conname||':'||pg_get_constraintdef(oid)
             FROM pg_constraint WHERE connamespace IN
               ('public'::regnamespace,'cq_spatial'::regnamespace,'etl_v2'::regnamespace)
          ) s)
        )
    """,
            db,
        )
    )
    summary["schema_sha256"] = hashlib.sha256(
        json.dumps(summary.pop("schema")).encode()
    ).hexdigest()
    return summary


def snapshot() -> dict:
    cid = _ready()
    _status(cid)
    return _snapshot(cid, DB)


def dump(path: Path) -> dict:
    cid = _ready()
    info = _status(cid)
    if shutil.disk_usage(path.parent).free < info["bytes"] * 2:
        raise RuntimeError("Insufficient space for PostgreSQL backup.")
    expected = _snapshot(cid, DB)
    with path.open("xb") as file:
        os.fchmod(file.fileno(), 0o600)
        _docker(
            "exec",
            cid,
            "pg_dump",
            "-w",
            "-U",
            USER,
            "-d",
            DB,
            "-Fc",
            "-Z",
            "3",
            "--no-acl",
            "--lock-wait-timeout=10s",
            target=file,
            timeout=7200,
        )
        os.fsync(file.fileno())
    with path.open("rb") as file:
        _docker("exec", "-i", cid, "pg_restore", "--list", source=file)
    if expected != _snapshot(cid, DB):
        raise RuntimeError("Archive changed during pg_dump. Retry with writers stopped.")
    return expected


def restore(path: Path, expected: dict) -> str:
    """Only use a verified, trusted project archive. Never adopt an existing target."""
    cid = _ready()
    info = _status(cid)
    free = int(_docker("exec", cid, "df", "-Pk", DATA).splitlines()[-1].split()[-3]) * 1024
    if free < max(info["bytes"] * 3, path.stat().st_size * 5):
        raise RuntimeError("Insufficient PostgreSQL volume space for isolated restore.")
    db = "nyc311_m1_test_" + uuid4().hex
    with path.open("rb") as file:
        _docker("exec", "-i", cid, "pg_restore", "--list", source=file)
        file.seek(0)
        _sql(cid, f'CREATE DATABASE "{db}" TEMPLATE template0', read=False)
        try:
            _docker(
                "exec",
                "-i",
                cid,
                "pg_restore",
                "-w",
                "-U",
                USER,
                "-d",
                db,
                "--no-owner",
                "--no-acl",
                "--single-transaction",
                "--exit-on-error",
                source=file,
                timeout=7200,
            )
            if _snapshot(cid, db) != expected:
                raise RuntimeError("Snapshot mismatch.")
        except Exception:
            raise RuntimeError(
                f"Restore or validation failed. Inspect isolated database {db}."
            ) from None
    return db
