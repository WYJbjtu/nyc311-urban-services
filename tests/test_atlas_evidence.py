"""Pin integrity, disclosure and map crosswalk do not require a database."""

import hashlib
import json
from pathlib import Path

import pytest
from fastapi import HTTPException

from backend.app.schemas.geography import DISTRICTS
from backend.app.services import evidence


def test_public_boundary_crosswalk() -> None:
    raw = Path("frontend/public/geography/nyc-districts.geojson").read_bytes()
    assert (
        hashlib.sha256(raw).hexdigest()
        == "fd5c336ac8e4876d83f739fb82f1ea92e040d91d54d3e784f916b6ac9973e471"
    )
    features = json.loads(raw)["features"]
    assert len(features) == 64
    pairs = set()
    for f in features:
        props = f["properties"]
        assert set(props) == {"district", "borough"}
        assert f["geometry"]["type"] in ("Polygon", "MultiPolygon")
        pairs.add((props["district"], props["borough"]))
    assert pairs == {(code, b) for code, (b, _) in DISTRICTS.items()} | {
        (None, b) for b, _ in DISTRICTS.values()
    }


def test_lab_has_only_measured_tiers_and_redacted_plan_keys() -> None:
    lab = evidence.lab()
    assert {r.rows for r in lab.measurements} == {1000, 5000, 100000, 1000000}
    assert len(lab.contracts) == 6 and "swap" in lab.stop_reason
    assert len(lab.measurements) == 16
    for r in lab.measurements:
        assert r.table_bytes + r.index_bytes == r.total_bytes and r.write_repetitions > 0
        for q in r.queries:
            assert q.repetitions > 0 and all(set(n) <= set(evidence.PLAN_KEYS) for n in q.nodes)


def test_changed_receipt_is_not_published(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(evidence, "DIR", tmp_path)
    (tmp_path / "scale-ingestion-v1.json").write_text("{}")
    with pytest.raises(HTTPException) as err:
        evidence.receipt("scale-ingestion-v1")
    assert err.value.status_code == 503
