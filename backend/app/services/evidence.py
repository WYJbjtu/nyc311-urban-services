"""Only named, content-pinned public receipts; never serve a directory or raw plans."""

import hashlib
import json
from pathlib import Path

from fastapi import HTTPException
from pydantic import BaseModel

from benchmarks.query_contracts import QUERY_CONTRACTS
from benchmarks.summary import PLAN_KEYS

DIR = Path(__file__).resolve().parents[3] / "docs/evidence"
PINS = {
    "member4-application-v1": "ae27d923d8df81cb5274751590af0684898988d1c53c21d9a21f3d843c9c5765",
    "scale-ingestion-v1": "aea0bebe2a1c1cf8f7fce1f8fabfbdcb6bd2b10b293ff1149b84f29e667f2aab",
    "performance": "362dcfc8b04d7962526e57dd2d724d284c7046699b3a1e21431ddd04a3a7cc87",
    "scale-100000-v1": "a8eabd5ac74736dd6f74697e74ddbbee0523f12786be6c04ae3286d5a086e22f",
    "scale-1000000-v1": "3957fe5e9a5117e0da14354394db15bf64538e1ef5ea379f47a86564622b6951",
    "scale-3000000-stop-v1": "fa53e6f590f0b0ea2f168986f25f250d7d26bcfa00db276ae5d000640a970359",
}


def receipt(name: str) -> dict:
    try:
        data = (DIR / (name + ".json")).read_bytes()
    except OSError:
        data = b""
    if hashlib.sha256(data).hexdigest() != PINS[name]:
        raise HTTPException(503, "evidence_unavailable")
    return json.loads(data)


class Timing(BaseModel):
    case: str
    matched: int
    agency: str | None
    repetitions: int
    server_ms: dict[str, float]
    client_ms: dict[str, float]
    nodes: list[dict[str, int | float | str]]


class Layout(BaseModel):
    rows: int
    layout: str
    configuration: str
    series: str
    measured_at: str
    selection: str
    write_repetitions: int
    load_ms: float | None
    table_bytes: int
    index_bytes: int
    total_bytes: int
    bytes_per_request: float
    dimension_bytes: int
    build_ms: float | None
    upsert_ms: float
    queries: list[Timing]


class Lab(BaseModel):
    version: int
    contracts: list[dict[str, str]]
    accepted: int
    months: list[str]
    disposition: dict[str, int]
    missing_points: int
    stop_reason: str
    measurements: list[Layout]
    board_client_ms: dict[str, float]
    board_matches: int
    routes_passed: int
    routes_tested: int


def lab() -> Lab:
    ingest = receipt("scale-ingestion-v1")
    measurements = []
    for name in ["performance", "scale-100000-v1", "scale-1000000-v1"]:
        data = receipt(name)
        for n, t in data["tiers"].items():
            for config in ["baseline", "candidate"]:
                v = t[config]
                for key, storage in v["storage"].items():
                    qs = []
                    for case, q in v["queries"].items():
                        sample = q["layouts"][key]
                        qs.append(
                            Timing(
                                case=case,
                                matched=q["matched"],
                                agency=q["parameters"].get("agency_code"),
                                repetitions=sample["repetitions"],
                                server_ms=sample["server_ms"],
                                client_ms=sample["client_ms"],
                                nodes=[
                                    {k: x for k, x in node.items() if k in PLAN_KEYS}
                                    for node in sample["median_run_nodes"]
                                ],
                            )
                        )
                    measurements.append(
                        Layout(
                            rows=int(n),
                            layout=key,
                            configuration=config,
                            series="New Year pilot" if name == "performance" else "2025 campaign",
                            measured_at=data.get("measured_at") or data["at"],
                            selection=data["selection"]["order"],
                            write_repetitions=v["upsert_probe"]["repetitions"],
                            load_ms=v["upsert_probe"]
                            .get("layout_insert_ms", {})
                            .get(key, {})
                            .get("median"),
                            dimension_bytes=sum(
                                r["total_bytes"]
                                for r in storage["relations"]
                                if r["relation_name"] in ("categories", "agencies", "data_sources")
                            ),
                            build_ms=t["index_build_ms"][key] if config == "candidate" else None,
                            upsert_ms=v["upsert_probe"]["client_ms"][key]["median"],
                            queries=qs,
                            **storage,
                        )
                    )
    routes = receipt("member4-application-v1")["asgi"]["routes"]
    return Lab(
        board_client_ms=routes["borough/boards"]["client_ms"],
        board_matches=routes["borough/boards"]["matched"],
        routes_passed=sum(r["http"] == 200 for r in routes.values()),
        routes_tested=len(routes),
        version=1,
        contracts=[
            dict(name=q.name, purpose=q.description, sql=q.sql.strip()) for q in QUERY_CONTRACTS
        ],
        accepted=ingest["accepted_facts"],
        months=ingest["complete_months"],
        disposition=ingest["dispositions"],
        missing_points=ingest["months"][-1]["dq"]["population"]["missing_point"],
        stop_reason=receipt("scale-3000000-stop-v1")["reason"],
        measurements=measurements,
    )
