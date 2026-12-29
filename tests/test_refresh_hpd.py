"""Two synthetic HPD releases; no live access or dependency on installed editions."""

import csv
import hashlib
import io
from pathlib import Path

import httpx
import pytest

from backend.app.ai import housing, housing_catalog, housing_store
from scripts import hpd, hpd_build, refresh_hpd
from scripts.hpd import B, V


def test_month_keys_and_scope() -> None:
    assert housing_store.months("2025-11-30", "2026-02-01") == [
        "2025-11",
        "2025-12",
        "2026-01",
        "2026-02",
    ]
    assert len(housing_store.months("2025-01-01", "2026-12-21")) == 24
    for value in ("2025-01-01", "2027-01-02", "2025-02-29", "2025-10-01' OR 1=1"):
        with pytest.raises(ValueError):
            hpd.cohort(value)
    assert hpd.cohort("2027-01-01").endswith("< '2027-01-01T00:00:00'")


def test_uninitialized_check_does_not_create_or_activate(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "hpd"
    monkeypatch.setattr(refresh_hpd, "ROOT", root)
    monkeypatch.setattr(refresh_hpd, "POINTER", root / "research.json")
    monkeypatch.setattr(refresh_hpd, "probe", lambda client: {V: {"last": "2026-02-12"}})
    assert refresh_hpd.run("check")["update"]
    with pytest.raises(ValueError, match="No accepted"):
        refresh_hpd.run("verify")
    with pytest.raises(ValueError, match="No earlier"):
        refresh_hpd.run("rollback")
    with pytest.raises(ValueError, match="Invalid HPD edition"):
        refresh_hpd.folder("../other")
    assert not root.exists()


def test_staged_refresh_resume_revision_and_rollback(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    pointer = tmp_path / "research.json"
    monkeypatch.setattr(refresh_hpd, "ROOT", tmp_path)
    monkeypatch.setattr(refresh_hpd, "POINTER", pointer)
    monkeypatch.setattr(hpd, "PAGE", 3)
    monkeypatch.setattr(
        hpd_build, "REVIEWED", {src: hashlib.sha256(src.encode()).hexdigest() for src in (B, V)}
    )
    monkeypatch.setattr(hpd_build, "codes", lambda path: [("550", "Mold", "CLEANING", "Mold")])
    old = tmp_path / "20251210T000000Z"
    current = False
    fail_second_page = False
    bad_control = False
    page_requests = []

    def inspect(client: httpx.Client, folder: Path, src: str) -> dict:
        (folder / hpd.DICTIONARY[src]).write_bytes(src.encode())
        return {
            "source": src,
            "fields": hpd.FIELDS[src],
            "dictionary_sha256": hpd_build.REVIEWED[src],
            "rowsUpdatedAt": 1 + current,
            "where": "",
        }

    def rows(src: str) -> list[dict]:
        if src == B:
            return [
                {
                    "buildingid": str(i),
                    "boroid": str(i),
                    "communityboard": "1",
                    "recordstatusid": "1",
                    "lifecycle": "Building",
                }
                for i in range(1, 6)
            ]
        return [
            {
                "violationid": str(i),
                "buildingid": str(min(i, 5)),
                "boroid": str(min(i, 5)),
                "class": "C",
                "ordernumber": "550",
                "novtype": "Original",
                "novissueddate": ("2026-12-21" if i == 7 else "2025-01-02") + "T00:00:00.000",
                "violationstatus": "Close" if current and i == 1 else "Open",
            }
            for i in ([1, 2, 3, 4, 6, 7] if current else [1, 2, 3, 4, 5])
        ]

    def get(client: httpx.Client, target: str, **params: str) -> httpx.Response:
        src = V if V in target else B
        data = rows(src)
        key = hpd.FIELDS[src][0]
        headers = {"last-modified": str(1 + current)}
        if "/api/views/" in target:
            return httpx.Response(200, json={"rowsUpdatedAt": 1 + current, "id": src})
        if target.endswith(".csv"):
            if src == V:
                expected = hpd.cohort("2026-12-23") if current else hpd.WHERE
                assert params["$where"].startswith(expected)
            after = (
                int(params["$where"].split()[-1]) if f"{key} >" in params.get("$where", "") else 0
            )
            page_requests.append((src, after))
            if fail_second_page and src == V and after:
                raise RuntimeError("simulated interruption")
            text = io.StringIO()
            writer = csv.DictWriter(text, fieldnames=hpd.FIELDS[src])
            writer.writeheader()
            writer.writerows([r for r in data if int(r[key]) > after][:3])
            return httpx.Response(200, text=text.getvalue(), headers=headers)
        if "$group" in params:
            groups = [{k: r[k] for k in params["$group"].split(",") if k in r} for r in data]
            for r, g in zip(data, groups, strict=True):
                if src == V:
                    g["month"] = r["novissueddate"][:7] + "-01T00:00:00.000"
                g["n"] = "2" if bad_control else "1"
            return httpx.Response(
                200, json=groups, headers=headers, request=httpx.Request("GET", hpd.SITE + target)
            )
        return httpx.Response(
            200,
            headers=headers,
            json=[
                {
                    "count": len(data),
                    "count_distinct_" + key: len(data),
                    "min_" + key: 1,
                    "max_" + key: int(data[-1][key]),
                }
            ],
        )

    monkeypatch.setattr(hpd, "inspect", inspect)
    monkeypatch.setattr(hpd, "get", get)
    monkeypatch.setattr(refresh_hpd, "get", get)
    hpd.acquire(old)
    hpd_build.build(old)
    legacy = hpd.sha(tmp_path / "accepted.sqlite")
    current = True
    latest = {
        "end_exclusive": "2026-12-23",
        B: {"updated": 2, "count": 5, "modified": "2"},
        V: {"updated": 2, "count": 6, "modified": "2", "first": "2025-01-02", "last": "2026-12-21"},
    }
    monkeypatch.setattr(refresh_hpd, "probe", lambda client: latest)
    assert refresh_hpd.run("check")["update"] and not pointer.exists()
    page_requests.clear()
    fail_second_page = True
    with pytest.raises(RuntimeError, match="simulated interruption"):
        refresh_hpd.run("refresh")
    assert not pointer.exists()
    fail_second_page = False
    bad_control = True
    with pytest.raises(ValueError, match="source counts disagree"):
        refresh_hpd.run("refresh")
    assert not pointer.exists()
    bad_control = False
    assert refresh_hpd.run("refresh")["count"] == 6
    assert page_requests == [(B, 0), (B, 3), (V, 0), (V, 3), (V, 3)]
    prior = pointer.read_bytes()
    assert refresh_hpd.run("verify")["count"] == 6
    assert refresh_hpd.run("refresh")["status"] == "unchanged"
    assert not refresh_hpd.run("check")["update"] and pointer.read_bytes() == prior
    monkeypatch.setenv("CITYQUERY_RESEARCH", "1")
    directory, receipt, complete, last = housing_catalog.pinned(tmp_path)
    assert (complete, last) == ("2026-11-30", "2026-12-21")
    monkeypatch.setattr(housing_store, "STORE", directory / "accepted.sqlite")
    monkeypatch.setattr(housing_store, "RECEIPT_SHA", receipt)
    monkeypatch.setattr(housing_store, "LAST", last)
    monkeypatch.setattr(housing_store, "END", complete)
    monkeypatch.setattr(housing, "LAST", last)
    query = housing.Housing(start="2025-01-01", end_inclusive=last, group_by=["month"])
    report = housing_store.aggregate(query, "H1")
    assert len(report.rows) == 24 and any("provisional" in note for note in report.notes)
    assert [(r.group, r.metrics["violations"]) for r in report.rows if r.metrics["violations"]] == [
        ("2025-01", 5),
        ("2026-12", 1),
    ]
    assert housing_store.research_status()["partial"] == ["2026-12"]
    with pytest.raises(ValueError, match="Outside HPD"):
        housing.Housing(start="2026-12-01", end_inclusive="2026-12-22")
    delta = refresh_hpd.read(directory / "accepted.json")["changes"]["violations"]
    assert (
        delta["new"],
        delta["absent"],
        delta["new_in_old_scope"],
        delta["changed"],
        delta["violationstatus"],
    ) == (2, 1, 1, 1, 1)
    assert refresh_hpd.run("rollback")["count"] == 5
    assert housing_catalog.pinned(tmp_path)[0] == tmp_path
    assert refresh_hpd.run("refresh")["count"] == 6
    assert len(page_requests) == 5 and hpd.sha(tmp_path / "accepted.sqlite") == legacy
    (directory / "accepted.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="integrity"):
        housing_catalog.pinned(tmp_path)
    with pytest.raises(ValueError, match="receipt"):
        refresh_hpd.run("verify")
