"""Production HTTP surface, independent of Docker, npm, or an installed live dataset."""

import json
from pathlib import Path

import httpx
import pytest

from backend.app import production
from backend.app.db.reader import Reader


@pytest.fixture
def bundle(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text(
        '<script src="/assets/index-abcd1234.js"></script><link href="/assets/index-abcd1234.css">'
    )
    for name in [
        "index-abcd1234.js",
        "index-abcd1234.css",
        "source-sans-3-latin-wght-normal-abcd1234.woff2",
        "source-serif-4-latin-wght-normal-abcd1234.woff2",
    ]:
        (assets / name).write_bytes(b"test asset")
    for name in ["leaflet.txt", "lucide.txt", "source-fonts-OFL.txt"]:
        (dist / "licenses").mkdir(exist_ok=True)
        (dist / "licenses" / name).write_text("test notice")
    (dist / "geography").mkdir()
    (dist / production.BOUNDARY).write_bytes(
        (production.DIST.parent / "public" / production.BOUNDARY).read_bytes()
    )
    (dist / "not-for-publication.txt").write_text("not published")
    monkeypatch.setattr(production, "DIST", dist)
    return dist


@pytest.mark.anyio
async def test_build_origin_and_api(bundle: Path) -> None:
    app = production.production_app()
    # No lifespan or DB needed: explicitly unavailable reader.
    app.state.reader = Reader(None)
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1:18731"
    ) as c:
        for path in ["/", "/index.html"]:
            assert (await c.get(path)).content == (bundle / "index.html").read_bytes()
        js = await c.get("/assets/index-abcd1234.js")
        assert js.headers["content-type"].startswith("text/javascript")
        assert (await c.head("/assets/index-abcd1234.js")).content == b""
        health = await c.get("/health")
        assert health.json() == {"status": "ok"} and health.headers["cache-control"] == "no-store"
        dataset = await c.get("/api/v1/dataset")
        assert dataset.status_code == 503 and dataset.json() == {"detail": "database_unavailable"}
        for path in [
            "/api/v1/unknown",
            "/api/v1/neighborhood/boundaries",
            "/api/v1/neighborhood/areas",
            "/api/v1/neighborhood/areas/BK0202",
            "/api/v1/neighborhood/tract-context",
            "/docs",
            "/redoc",
            "/openapi.json",
            "/docs/oauth2-redirect",
            "/.env",
            "/not-for-publication.txt",
            "/src/main.tsx",
            "/.local/cityquery-server/active",
            "/docs/evidence/performance.json",
            "/assets/index-abcd1234.js.map",
            "/assets/",
            "/api/v1/dataset/",
        ]:
            r = await c.get(path)
            assert r.status_code == 404 and r.json() == {"detail": "Not Found"}
        assert (await c.post("/")).status_code == 405
        assert (await c.get("/", headers={"Host": "unapproved.invalid"})).status_code == 400


def test_only_reachable_manifest_chunks_are_exposed(bundle: Path) -> None:
    (bundle / ".vite").mkdir()
    manifest = bundle / ".vite/manifest.json"
    graph = {
        "index.html": {"file": "assets/index-abcd1234.js", "dynamicImports": ["map"]},
        "map": {
            "file": "assets/map-aaaa1111.js",
            "css": ["assets/map-aaaa1111.css"],
            "imports": ["ui"],
        },
        "ui": {"file": "assets/ui-bbbb2222.js", "imports": ["map"]},
        "unrelated": {"file": "assets/report-cccc3333.js"},
    }
    for name in ["map-aaaa1111.js", "map-aaaa1111.css", "ui-bbbb2222.js", "report-cccc3333.js"]:
        (bundle / "assets" / name).write_bytes(b"chunk")
    manifest.write_text(json.dumps(graph))
    actual = production.public_bundle(bundle)
    assert actual["/assets/map-aaaa1111.css"] == (b"chunk", "text/css")
    assert actual["/assets/ui-bbbb2222.js"] == (b"chunk", "text/javascript")
    assert "/assets/report-cccc3333.js" not in actual and "/.vite/manifest.json" not in actual
    graph["map"]["file"] = "assets/../report-cccc3333.js"
    manifest.write_text(json.dumps(graph))
    with pytest.raises(ValueError, match="Unexpected build chunk"):
        production.public_bundle(bundle)


def test_reject_missing_or_unreviewed_build(bundle: Path) -> None:
    (bundle / production.BOUNDARY).write_text("{}")
    with pytest.raises(ValueError, match="boundary"):
        production.production_app()
    (bundle / "index.html").unlink()
    with pytest.raises(ValueError, match="asset"):
        production.production_app()


def test_build_with_source_map_refused(bundle: Path) -> None:
    (bundle / "assets/index-abcd1234.js").write_text("//# sourceMappingURL=test.map")
    with pytest.raises(ValueError, match="source maps"):
        production.production_app()


def test_linked_asset_refused(bundle: Path, tmp_path: Path) -> None:
    other = tmp_path / "unpublished.txt"
    other.write_text("not public")
    entry = bundle / "licenses/leaflet.txt"
    entry.unlink()
    try:
        entry.symlink_to(other)
    except OSError:
        pytest.skip("symlink privileges not available")
    with pytest.raises(ValueError, match="linked"):
        production.production_app()
