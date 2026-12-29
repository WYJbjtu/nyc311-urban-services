"""2024 ACS Summary File parsing, release filters, controls and failure behavior. No HTTP."""

import io
import json
import zipfile
from pathlib import Path

import httpx
import pytest

from backend.app.ai import acs_store as store
from scripts import acs

HEADER = b"GEO_ID|B01003_E001|B01003_M001\n"
BRONX = b"0500000US36005|1404779|-555555555\n"
GEO = {"36005": ("county", "Bronx County, New York", "0500000US36005")}


def test_stream_only_nyc_component_zero_and_keep_exact_raw_lines(tmp_path: Path) -> None:
    path = tmp_path / store.filename("B01003")
    included = BRONX + b"1400000US36005000100|0|12\r\n1600000US3651000|8483844|-555555555"
    data = (
        HEADER
        + b"1400000US36003000100|12|2\n0500090US36005|1|2\n1500000US360050001001|3|1\n"
        + included
    )
    meta = acs.subset(httpx.Response(200, content=data), path, path.name)
    assert path.read_bytes() == HEADER + included
    assert meta["source_bytes"] == len(data) and meta["retained_lines"] == 4
    assert meta["sha256"] == store.digest(path)
    assert meta["source_sha256"] != meta["sha256"]


def test_duplicate_missing_foreign_and_mismatched_columns_rejected(tmp_path: Path) -> None:
    path = tmp_path / "sample.dat"
    path.write_bytes(HEADER + BRONX)
    assert list(store.records(path, "B01003", GEO)) == [
        ("36005", "B01003_001", 1404779, None, None, "*****", "1404779", "-555555555")
    ]
    for bad in (
        HEADER + BRONX * 2,
        HEADER,
        HEADER + BRONX.replace(b"36005", b"36003"),
        HEADER.replace(b"M001", b"E001") + BRONX,
        HEADER + BRONX.strip() + b"|2\n",
    ):
        path.write_bytes(bad)
        with pytest.raises(ValueError):
            list(store.records(path, "B01003", GEO))


def test_composition_must_reconcile(tmp_path: Path) -> None:
    path = tmp_path / "test.dat"
    path.write_text(
        "GEO_ID|B25002_E001|B25002_M001|B25002_E002|B25002_M002|B25002_E003|B25002_M003\n"
        "0500000US36005|100|5|88|5|9|3\n"
    )
    with pytest.raises(ValueError, match="composition"):
        list(store.records(path, "B25002", GEO))


@pytest.mark.parametrize(
    ("table", "e", "m", "ea", "ma"),
    [
        ("B19013", "-666666666", "-222222222", "-", "**"),
        ("B25064", "3501", "-333333333", "median+", "***"),
        ("B19013", "250001", "-333333333", "median+", "***"),
        ("B19013", "-888888888", "-888888888", "(X)", "(X)"),
        ("B19013", "-999999999", "-999999999", "N", "N"),
        ("B19013", "", "null", "null", "null"),
    ],
)
def test_annotations_are_not_point_estimates(table: str, e: str, m: str, ea: str, ma: str) -> None:
    assert store.pair(table, e, m) == (None, None, ea, ma, e, m)


def test_zero_is_an_estimate_not_a_missing_code() -> None:
    assert store.pair("B01003", "0", "12")[:4] == (0, 12, None, None)
    for e, m in (("-1", "3"), ("10", "-333333333"), ("0", "-1"), ("null", "1")):
        with pytest.raises(ValueError):
            store.pair("B01003", e, m)


def test_cached_artifact_checksum_cannot_be_bypassed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(acs, "RAW", tmp_path)
    name = store.filename("B01003")
    with httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, content=HEADER + BRONX))
    ) as client:
        meta = acs.artifact(client, name, offline=False)
        assert acs.artifact(client, name, offline=True) == meta
        (tmp_path / name).write_bytes(HEADER)
        with pytest.raises(ValueError, match="checksum"):
            acs.artifact(client, name, offline=False)
    with pytest.raises(ValueError, match="fingerprint"):
        store.build(tmp_path, [meta])
    assert not (tmp_path / "accepted.sqlite").exists()


def test_variance_replicate_zip_only_retains_nyc_records(tmp_path: Path) -> None:
    path = tmp_path / "B01003_36.csv"
    data = io.BytesIO()
    header = b"TBLID,GEOID,NAME,ORDER,TITLE,ESTIMATE,MOE\n"
    line = b'B01003,1400000US36005000100,"Example, New York",1,Total,42,10\n'
    with zipfile.ZipFile(data, "w") as archive:
        archive.writestr("140/" + path.name, header + line + line.replace(b"36005", b"36001"))
    acs.control_subset(httpx.Response(200, content=data.getvalue()), path, path.name)
    assert path.read_bytes() == header + line


@pytest.mark.skipif(not (store.ROOT / "accepted.json").exists(), reason="Local ACS release absent")
def test_published_snapshot_matches_nyc_shells_and_official_geographies() -> None:
    manifest = json.loads((store.ROOT / "accepted.json").read_text())
    assert store.digest(store.ROOT / "accepted.sqlite") == manifest["sqlite_sha256"]
    assert manifest["source_fingerprint"] == store.FINGERPRINT
    assert manifest["quality"]["cells"] == 237966
    raw = store.ROOT / "raw"
    definitions = {r[0]: r[1:] for r in store.definitions(raw / store.SHELLS)}
    assert len(definitions) == 102
    assert definitions["B01001_003"][0] == "Total: / Male: / Under 5 years"
    assert definitions["B01001_027"][0] == "Total: / Female: / Under 5 years"
    assert definitions["B25070_011"][0] == "Total: / Not computed"
    assert definitions["B25064_001"][1] == "Renter-occupied housing units paying cash rent"
    assert {k for k, v in definitions.items() if not v[-1]} == {"B25064_001", "B19013_001"}
    assert len(store.geographies(raw / store.GEOS)) == 2333
