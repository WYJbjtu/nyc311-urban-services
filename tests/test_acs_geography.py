"""Public geographic relationships, with no requests or network needed."""

import hashlib
import json
from pathlib import Path

import pytest

from backend.app.ai import acs_geography as lookup
from backend.app.schemas.geography import DISTRICTS
from scripts import acs_geography as builder


def test_unreviewed_area_not_returned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "areas.json"
    monkeypatch.setattr(lookup, "STORE", path)
    assert lookup.cdta_for_district(204) is None
    rows = {"BX04": {"name": "BX04 example", "district": 204, "tracts": ["36005000100"]}}
    data = json.dumps(rows).encode()
    path.write_bytes(data)
    assert lookup.cdta_for_district(204) is None
    monkeypatch.setattr(lookup, "CDTAS_SHA256", hashlib.sha256(data).hexdigest())
    assert lookup.cdta_for_district(204) == ("BX04 example", ["36005000100"])
    assert lookup.cdta_for_district(205) is None
    assert lookup.cdta_for_district(481) is None
    path.write_bytes(data + b" ")
    assert lookup.cdta_for_district(204) is None


@pytest.mark.parametrize("key", ["36005000100", "3600500100", "36001000100"])
def test_equivalence_duplicate_wrong_length_or_county(
    key: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(builder, "RAW", tmp_path)
    (tmp_path / "equiv.csv").write_text(
        f"geoid,ntacode,cdtacode\n36005000100,QN0151,QN01\n{key},QN0151,QN01\n"
    )
    with pytest.raises(ValueError, match="Unexpected or duplicate tract"):
        builder.crosswalk()


@pytest.mark.skipif(not lookup.STORE.exists(), reason="requires pinned NYC DCP geography")
def test_pinned_dcp_membership() -> None:
    areas = json.loads(lookup.STORE.read_bytes())
    all_ids = [t for area in areas.values() for t in area["tracts"]]
    assert len(all_ids) == len(set(all_ids)) == 2327
    assert len(areas) == 71
    assert sum(a["district"] is None for a in areas.values()) == 12
    assert {a["district"] for a in areas.values()} == {None, *DISTRICTS}
    assert "36005000100" in areas["QN01"]["tracts"]
    assert "36061030900" in areas["BX08"]["tracts"]
    assert "36047990100" in areas["BK13"]["tracts"]
    assert "36081990100" in areas["QN84"]["tracts"]
    assert lookup.cdta_for_district(481) is None
    assert lookup.cdta_for_district(164) is None
    assert lookup.cdta_for_district(204) == (
        "BX04 Highbridge-Concourse (CD 4 Approximation)",
        areas["BX04"]["tracts"],
    )
    assert len(areas["BX04"]["tracts"]) == 33
    for area in areas.values():
        if area["district"] is not None:
            assert lookup.cdta_for_district(area["district"]) == (area["name"], area["tracts"])
