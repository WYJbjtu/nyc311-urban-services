"""Offline maintenance/recovery tests. Only synthetic files go to pytest temporary paths."""

import io
import json
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import httpx
import pytest

from backend.app.ai import rentals
from backend.app.ai.meaning import objective
from backend.app.ai.rental_scope import align
from scripts import metro_fmr, safmr
from scripts import refresh_market as refresh
from scripts import rental_market as market

ACTIVE = "20251201T120000Z"
NEXT = "20260101T120000Z"
HEADERS = {
    "Date": "Mon, 01 Dec 2025 12:00:00 GMT",
    "Last-Modified": "Sat, 01 Nov 2025 00:00:00 GMT",
    "Content-Type": "application/octet-stream",
    "ETag": '"v1"',
}


def test_interrupt_resume_and_corrupt_checkpoint(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(market, "ROOT", tmp_path)
    folder = tmp_path / ACTIVE
    folder.mkdir()
    safmr.write(tmp_path / "accepted.json", {"path": ACTIVE + "/market.json"})
    files = refresh.FILES[:3]
    monkeypatch.setattr(refresh, "FILES", files)
    archive = io.BytesIO()
    with ZipFile(archive, "w") as zipped:
        zipped.writestr("a.csv", "synthetic")
    raw = archive.getvalue()
    pins = {name: refresh.fingerprint(httpx.Headers(HEADERS), len(raw)) for _, name, _ in files}
    _, copy, proof = files[2]
    local = {**pins, files[0][1]: {}, files[1][1]: {}}
    (folder / copy).write_bytes(raw)
    (folder / (proof + ".headers")).write_bytes(b"original receipt")
    calls = []

    def handle(request: httpx.Request) -> httpx.Response:
        calls.append(str(request.url))
        if len(calls) == 2:
            return httpx.Response(429)
        return httpx.Response(
            200, headers={**HEADERS, "Content-Length": str(len(raw))}, stream=httpx.ByteStream(raw)
        )

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        with pytest.raises(ValueError, match="429"):
            refresh.stage(client, pins, ACTIVE, local)
        pending = refresh.read(tmp_path / "pending.json")
        assert len(pending["files"]) == 1
        edition = refresh.stage(client, pins, ACTIVE, local)
        assert edition == pending["edition"]
        assert calls == [files[0][0], files[1][0], files[1][0]]
        assert refresh.batch(refresh.read(tmp_path / "accepted.json")) == ACTIVE
        staged = tmp_path / edition
        assert (staged / (proof + ".headers")).read_bytes() == b"original receipt"
        (staged / copy).write_bytes(b"damage")
        assert (folder / copy).read_bytes() == raw
        with pytest.raises(ValueError, match="checksum"):
            refresh.stage(client, pins, ACTIVE, local)


def test_check_is_read_only_and_refresh_requires_new_terms_review(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(market, "ROOT", tmp_path)
    monkeypatch.delenv("CITYQUERY_MARKET_TERMS_REVIEWED", raising=False)
    safmr.write(tmp_path / "accepted.json", {"path": ACTIVE + "/market.json"})
    monkeypatch.setattr(refresh, "check_hud", lambda _: {"metro_fmr": "not available"})
    monkeypatch.setattr(refresh, "remote_files", lambda _: {"file": {"etag": "b"}})
    monkeypatch.setattr(refresh, "local_files", lambda _: {"file": {"etag": "a"}})
    monkeypatch.setattr(refresh, "verify", lambda: {})
    never = Mock(side_effect=AssertionError("No acquisition"))
    monkeypatch.setattr(refresh, "stage", never)
    assert refresh.run("check")["changed"] == ["file"]
    with pytest.raises(ValueError, match="Review source terms"):
        refresh.run("refresh")
    assert [p.name for p in tmp_path.iterdir()] == ["accepted.json"]
    never.assert_not_called()


def test_guarded_activation_and_reversible_rollback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(market, "ROOT", tmp_path)
    previous, successor = [{"path": t + "/market.json"} for t in (ACTIVE, NEXT)]
    pointer = tmp_path / "accepted.json"
    safmr.write(pointer, previous)
    verify = Mock(side_effect=ValueError("bad receipt"))
    monkeypatch.setattr(refresh, "verify_market", verify)
    monkeypatch.setattr(refresh, "verify", lambda: {})
    with pytest.raises(ValueError, match="bad receipt"):
        refresh.switch(previous, successor)
    assert refresh.read(pointer) == previous
    assert not (tmp_path / "previous.json").exists()
    verify.side_effect = None
    refresh.switch(previous, successor)
    assert refresh.read(pointer) == successor
    with pytest.raises(ValueError, match="moved"):
        refresh.switch(previous, successor)
    refresh.run("rollback")
    assert refresh.read(pointer) == previous
    assert refresh.read(tmp_path / "previous.json") == successor
    assert refresh.read(tmp_path / "history" / (ACTIVE + ".json")) == previous


def test_reconciliation_counts_and_dropped_series(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(market, "ROOT", tmp_path)
    for name, values in [
        (ACTIVE, {"2025-01": 3, "2025-02": None}),
        (NEXT, {"2025-01": 4, "2025-02": 0, "2025-03": 2}),
    ]:
        folder = tmp_path / name
        folder.mkdir()
        safmr.write(
            folder / "market.json",
            [{"region_id": "example", "metric": "inventory", "bedrooms": None, "values": values}],
        )
    assert refresh.changes(ACTIVE, NEXT) == {"new_cells": 1, "revised_cells": 2}
    with pytest.raises(ValueError, match="regressed"):
        refresh.changes(NEXT, ACTIVE)


def _synthetic_edition(root: Path, edition: str, revised: bool) -> dict:
    def archive(entries: dict[str, bytes]) -> bytes:
        buf = io.BytesIO()
        with ZipFile(buf, "w") as zip_file:
            for name, data in entries.items():
                zip_file.writestr(name, data)
        return buf.getvalue()

    folder = root / edition
    folder.mkdir()
    areas = ["NYC,,city", *(f"{b},{b},borough" for b in market.BOROUGHS), "Demo,BRONX,neighborhood"]
    for segment, (_, filename, _) in market.STREET_FILES.items():
        entries = {}
        for stem, metric in market.METRICS.items():
            name = stem + "_" + segment
            first = {
                "asking": "101" if revised else "100",
                "inventory": "8",
                "discount_pct": "0.25",
            }[metric]
            header = "areaName,Borough,areaType,2025-01" + (",2025-02" if revised else "")
            rows = [a + "," + first + ("," + first if revised else "") for a in areas]
            entries[name + ".zip"] = archive({name + ".csv": "\n".join([header, *rows]).encode()})
        (folder / filename).write_bytes(archive(entries))
    for kind, (_, filename, _) in market.ZORI_FILES.items():
        keys, rows = {
            "City": ("Metro,CountyName", ["6181,1,New York,city,NY,NY,metro,Queens County"]),
            "County": (
                "Metro,StateCodeFIPS,MunicipalCodeFIPS",
                [
                    f"{code},1,{county},county,NY,NY,metro,36,{code}"
                    for county, (code, _) in market.COUNTIES.items()
                ],
            ),
            "Zip": (
                "City,Metro,CountyName",
                ["44444,1,10000,zip,NY,NY,New York,metro,Queens County"],
            ),
        }[kind]
        header = "RegionID,SizeRank,RegionName,RegionType,StateName,State," + keys + ",2025-01-31"
        (folder / filename).write_text("\n".join([header, *(s + ",100.5" for s in rows)]))
    for _, _, token in refresh.FILES:
        (folder / (token + ".headers")).write_text(
            "HTTP/1.1 200\n" + "\n".join(f"{k}: {v}" for k, v in HEADERS.items())
        )
    return market.build(edition, root, activate=not revised)


def test_seven_file_activation_and_replay_without_mutating_current(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(market, "ROOT", tmp_path)
    old = _synthetic_edition(tmp_path, ACTIVE, False)
    new = _synthetic_edition(tmp_path, NEXT, True)
    current = tmp_path / "accepted.json"
    assert refresh.read(current) == old
    assert refresh.changes(ACTIVE, NEXT) == {"new_cells": 84, "revised_cells": 28}
    assert refresh.verify_market(new) == {"present": 175}
    refresh.switch(old, new)
    assert refresh.read(current) == new
    refresh.switch(new, old)
    assert refresh.read(current) == old
    (tmp_path / NEXT / "market.json").write_bytes(b"[]")
    with pytest.raises(ValueError, match="Changed market.json"):
        refresh.switch(old, new)
    assert refresh.read(current) == old


def test_two_year_request_uses_independent_latest_release() -> None:
    text = "过去两年纽约各区的租金趋势怎么样？"
    proposal = rentals.Rental(level="city", end="2025-10", months=10)
    aligned = align(proposal, objective(text), text, [], False)
    assert aligned.months == 24 and aligned.start is None and aligned.end is None
    assert aligned.level == "borough" and not aligned.boroughs


@pytest.mark.skipif(
    not all((p / "accepted.json").exists() for p in (market.ROOT, safmr.ROOT, metro_fmr.ROOT)),
    reason="requires local editions",
)
def test_market_replay_native_clocks_and_separate_metro() -> None:
    counts = refresh.verify()
    street, zori, hud = rentals.research_status()
    assert street["count"] + zori["count"] == counts["present"]
    assert street["missing_cells"] + zori["missing_cells"] == counts["missing"]
    assert street["published"] is None and zori["published"] is None
    assert hud["missing"] == ["FY2025", "FY2027"]
    revised, current = rentals.metro_fmr()
    assert revised["effective"] == "2025-04-28" and revised["end"] == "2025-09-30"
    assert current["effective"] == hud["first"] and current["end"] == hud["last"]
    assert revised["rents"][2] == 2780 and current["rents"][2] == 2910
    assert hud["fmr"]["count"] == 10 and hud["count"] == 1180
    for info, metric in [(street, "asking"), (zori, "zori")]:
        result = rentals.analyze(rentals.Rental(metric=metric, level="borough", months=24), "R1")
        assert max(r.period for r in result.rows) == info["last"][:7]
        assert len({r.label for r in result.rows}) == 5
        assert set(result.public()) == {"id", "metric", "status", "action"}
        assert "rows" not in json.dumps(result.public())
