"""Offline tests for opt-in market downloads; no real HTTP or project edition writes."""

import io
from contextlib import nullcontext
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import Mock, call
from zipfile import ZipFile

import httpx
import pytest

from scripts import rental_market as market

EDITION = "20251201T120000Z"
DATE = "Mon, 01 Dec 2025 12:00:00 GMT"
MODIFIED = "Sat, 01 Nov 2025 00:00:00 GMT"
CSV = b"RegionID,SizeRank,RegionName,RegionType,StateName,State,Metro,CountyName\n"


def archive() -> bytes:
    buf = io.BytesIO()
    with ZipFile(buf, "w") as z:
        z.writestr("example.csv", "example")
    return buf.getvalue()


def response(body: bytes, status: int = 200, **headers: str) -> httpx.Response:
    return httpx.Response(
        status,
        headers={
            "Date": DATE,
            "Last-Modified": MODIFIED,
            "Content-Type": "application/octet-stream",
            "Content-Length": str(len(body)),
            "Set-Cookie": "not-for-storage=1",
            **headers,
        },
        stream=httpx.ByteStream(body),
    )


@pytest.fixture(autouse=True)
def stream(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Mock:
    clock = Mock(wraps=datetime)
    clock.now.return_value = datetime(2025, 12, 1, 12, tzinfo=UTC)
    monkeypatch.setattr(market, "datetime", clock)
    monkeypatch.setattr(market, "ROOT", tmp_path)
    mock = Mock(side_effect=AssertionError("Unexpected HTTP"))
    monkeypatch.setattr(httpx, "stream", mock)
    return mock


def test_download_only_fixed_files_and_build_readable_receipts(
    tmp_path: Path, stream: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    accepted = tmp_path / "accepted.json"
    accepted.write_bytes(b"previous")
    street = "https://streeteasy-market-data-download.s3.amazonaws.com/rentals/"
    zillow = "https://files.zillowstatic.com/research/public_csvs/zori/"
    raw_zip = archive()
    expected = [
        (street + pack + ".zip", f"rentals-{pack}.zip", receipt, raw_zip)
        for pack, receipt in [
            ("All", "street"),
            ("Studio", "studio"),
            ("OneBd", "onebd"),
            ("TwoBd", "twobd"),
        ]
    ]
    for kind in ("City", "County", "Zip"):
        name = f"{kind}_zori_uc_sfrcondomfr_sm_month.csv"
        expected.append((zillow + name, name, kind.lower(), CSV))
    stream.side_effect = [nullcontext(response(data)) for *_, data in expected]
    market.main(["--download"])
    assert capsys.readouterr().out.strip() == EDITION
    assert accepted.read_bytes() == b"previous"
    folder = tmp_path / EDITION
    assert folder.stat().st_mode & 0o777 == 0o700
    assert len(list(folder.iterdir())) == 14
    assert all(path.stat().st_mode & 0o777 == 0o600 for path in folder.iterdir())
    assert stream.call_args_list == [
        call(
            "GET",
            url,
            headers={"Accept-Encoding": "identity"},
            timeout=30,
            verify=True,
            trust_env=False,
            follow_redirects=False,
        )
        for url, *_ in expected
    ]
    for url, name, receipt, data in expected:
        raw, info = market.source(folder, url, name, receipt)
        assert raw == data
        assert info["observed_at"] == "2025-12-01T12:00:00+00:00"
        assert info["last_modified"] == "2025-11-01T00:00:00+00:00"
        assert info["release"] is None
        assert b"not-for-storage" not in (folder / info["headers"]).read_bytes()
    with pytest.raises(FileExistsError):
        market.main(["--download"])
    assert stream.call_count == 7
    assert (folder / "rentals-All.zip").read_bytes() == raw_zip


def test_build_remains_offline(
    tmp_path: Path, stream: Mock, monkeypatch: pytest.MonkeyPatch
) -> None:
    build = Mock()
    monkeypatch.setattr(market, "build", build)
    market.main([EDITION])
    build.assert_called_once_with(EDITION, tmp_path)
    for args in ([], ["--down"], ["--download", EDITION], ["--download", "https://example.org"]):
        with pytest.raises(SystemExit) as exc:
            market.main(args)
        assert exc.value.code == 2
    stream.assert_not_called()


@pytest.mark.parametrize("status", [206, 301, 302, 403, 429, 500])
def test_download_stops_on_first_non_200(tmp_path: Path, stream: Mock, status: int) -> None:
    stream.side_effect = [
        nullcontext(response(archive())),
        nullcontext(response(b"challenge", status, Location="https://example.org/")),
    ]
    with pytest.raises(ValueError, match=f"HTTP {status}"):
        market.main(["--download"])
    assert stream.call_count == 2
    assert not list(tmp_path.iterdir())


def test_csv_limit_checked_before_read() -> None:
    reply = response(CSV, **{"Content-Length": "16000001"})
    with pytest.raises(ValueError, match="Content-Length"):
        market.read_download(reply, False)
    assert not reply.is_stream_consumed


@pytest.mark.parametrize(
    ("headers", "reason"),
    [
        ({"Content-Type": "text/html"}, "Challenge"),
        ({"cf-mitigated": "challenge"}, "Challenge"),
        ({"x-amzn-waf-action": "captcha"}, "Challenge"),
        ({"Content-Encoding": "gzip"}, "unexpected"),
        ({"Content-Length": ""}, "Content-Length"),
        ({"Content-Length": "2000001"}, "Content-Length"),
        ({"Content-Length": "1"}, "Excess"),
        ({"Content-Length": "2000000"}, "Truncated"),
        ({"Last-Modified": "Tue, 02 Dec 2025 00:00:00 GMT"}, "times"),
    ],
)
def test_download_rejects_invalid_response(headers: dict[str, str], reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        market.read_download(response(archive(), **headers), True)


@pytest.mark.parametrize("is_archive", [True, False])
def test_download_rejects_disguised_challenge(is_archive: bool) -> None:
    with pytest.raises(ValueError, match="Expected"):
        market.read_download(response(b"<html>verify you are human</html>"), is_archive)
