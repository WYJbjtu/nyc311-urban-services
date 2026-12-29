"""SAFMR identity, vintage, geographic applicability and local receipt tests."""

import json
from pathlib import Path

import pytest

from scripts import safmr


def table(*zips: str) -> dict:
    return {
        "fields": [{"name": key} for key in safmr.FIELDS],
        "features": [
            {
                "attributes": {
                    "ID": z,
                    "HUD_CODE": "METRO35620MM5600",
                    "FMR_NAME": "New York, NY HUD Metro FMR Area",
                    "SAFMR_1BR": None,
                    "SAFMR_4BR": 4000,
                    "SAFMR_0BR": 1800,
                    "SAFMR_3BR": 3000,
                    "SAFMR_2BR": 2500,
                }
            }
            for z in zips
        ],
    }


def test_safmr_project_filters_hmfa_and_preserves_missing_bedroom() -> None:
    src = table("10501", "10115", "10027")
    rows = safmr.project(src, {"10027"}, {"10115", "10027"})
    assert [r["zip"] for r in rows] == ["10027", "10115"]
    assert rows[0]["rents"] == [1800, None, 2500, 3000, 4000]
    assert rows[0]["release"] == "2025-08-22"
    assert rows[0]["effective"] == "2025-10-01"
    assert rows[0]["end"] == "2026-09-30"
    assert rows[0]["year"] == 2026
    assert safmr.project(src, {"10027"}, {"10115"}) == rows


@pytest.mark.parametrize("bad", [0, -1, 1200.25, "1200", True])
def test_safmr_bad_rent_is_not_zero_or_missing(bad: object) -> None:
    src = table("10027")
    src["features"][0]["attributes"]["SAFMR_1BR"] = bad
    with pytest.raises(ValueError, match="dollars"):
        safmr.project(src, {"10027"}, set())


def test_safmr_rejects_duplicate_changed_source_and_wrong_hmfa() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        safmr.project(table("10027", "10027"), {"10027"}, set())
    src = table("10027")
    src["features"][0]["attributes"]["HUD_CODE"] = "other"
    with pytest.raises(ValueError, match="invalid"):
        safmr.project(src, {"10027"}, set())
    src["fields"][-1]["name"] = "SAFMR_4BR_90_Payment_Standard"
    with pytest.raises(ValueError, match="changed"):
        safmr.project(src, {"10027"}, set())
    with pytest.raises(ValueError, match="Partial"):
        safmr.project({**table("10027"), "exceededTransferLimit": True}, {"10027"}, set())


def test_safmr_rejects_unreviewed_vintage() -> None:
    item = {
        "id": safmr.ITEM,
        "owner": "HUD.Official.Content",
        "access": "public",
        "url": safmr.SERVICE,
        "description": "Date of Coverage: Fiscal Year 2027",
    }
    with pytest.raises(ValueError, match="vintage"):
        safmr.check_vintage(item, {}, {})


def test_safmr_geography_is_text_and_unique() -> None:
    assert safmr.codes([{"zipcode": "10027"}, {"lots": "13"}], "zipcode") == {"10027"}
    assert safmr.codes([{"zcta5": "07305"}], "zcta5") == {"07305"}
    for data in [[{"zcta5": "7305"}], [{"zcta5": "10027"}] * 2, [{}]]:
        with pytest.raises(ValueError, match="geography"):
            safmr.codes(data, "zcta5")


def test_safmr_replay_refuses_changed_raw_artifact(tmp_path: Path) -> None:
    name, url = next(iter(safmr.sources().items()))
    file = tmp_path / name
    file.write_text("original")
    safmr.write(
        tmp_path / "manifest.json",
        {
            "schema_version": 1,
            "edition": tmp_path.name,
            "raw": {name: {"url": url, "sha256": safmr.sha(file)}},
        },
    )
    file.write_text("changed")
    with pytest.raises(ValueError, match="Unverified artifact"):
        safmr.acquire(tmp_path)
    assert file.read_text() == "changed"


@pytest.mark.skipif(not (safmr.ROOT / "accepted.json").exists(), reason="no local HUD edition")
def test_safmr_accepted_edition_independent_full_schema_values() -> None:
    receipt = json.loads((safmr.ROOT / "accepted.json").read_bytes())
    folder = (safmr.ROOT / receipt["path"]).parent
    assert safmr.verify(folder) == receipt
    # No HTTP on replay. Parse the other download independently of the projection.
    safmr.acquire(folder)
    raw = json.loads((folder / "crosscheck.geojson").read_bytes())
    postal = {r.get("zipcode") for r in json.loads((folder / "pluto.json").read_bytes())}
    areas = {r["zcta5"] for r in json.loads((folder / "zcta.json").read_bytes())}
    expected = {}
    for feature in raw["features"]:
        row = feature["properties"]
        if row["ID"] in postal | areas:
            assert row["FMR_NAME"] == "New York, NY HUD Metro FMR Area"
            expected[row["ID"]] = [
                row["SAFMR_0BR"],
                row["SAFMR_1BR"],
                row["SAFMR_2BR"],
                row["SAFMR_3BR"],
                row["SAFMR_4BR"],
            ]
    result = json.loads((folder / "nyc.json").read_bytes())
    assert {r["zip"]: r["rents"] for r in result} == expected
    assert expected["10027"] == [2350, 2460, 2700, 3380, 3670]
    assert expected["11201"] == [3800, 3990, 4370, 5470, 5950]
    assert expected["10451"] == [2170, 2260, 2510, 3120, 3370]
    assert "10501" not in expected  # HMFA alone is too broad.
    assert "07305" not in expected  # NYC ZCTA reference alone is too broad.
