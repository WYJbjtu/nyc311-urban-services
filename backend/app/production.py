"""Local production profile. Only explicitly registered build artifacts are HTTP resources."""

import hashlib
import json
import re
from collections.abc import Callable
from pathlib import Path

from fastapi import FastAPI, Request, Response
from starlette.middleware.base import RequestResponseEndpoint
from starlette.middleware.trustedhost import TrustedHostMiddleware

from backend.app.main import create_app

DIST = Path(__file__).resolve().parents[2] / "frontend/dist"
BOUNDARY = "geography/nyc-districts.geojson"
BOUNDARY_SHA256 = "fd5c336ac8e4876d83f739fb82f1ea92e040d91d54d3e784f916b6ac9973e471"
CSP = (
    "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: https://tile.openstreetmap.org; font-src 'self'; "
    "connect-src 'self'; base-uri 'none'; object-src 'none'; frame-ancestors 'none'; "
    "form-action 'self'"
)


def public_bundle(dist: Path) -> dict[str, tuple[bytes, str]]:
    """Snapshot the small, trusted Vite build at startup. Never accept a request path as a file."""

    def checked(name: str) -> Path:
        path = dist / name
        if path.resolve() != path or not path.is_file():
            raise ValueError("Missing or linked production asset; rebuild locally before starting")
        return path

    assets = dist / "assets"
    if assets.resolve() != assets or not assets.is_dir():
        raise ValueError("Expected local frontend/dist/assets; build the production frontend first")
    names = {
        "index.html": "text/html",
        BOUNDARY: "application/geo+json",
        **{
            f"licenses/{name}": "text/plain"
            for name in ("leaflet.txt", "lucide.txt", "source-fonts-OFL.txt")
        },
    }
    # Do not publish arbitrary files from dist/public, source maps, nor directory listings.
    entries = [p.name for p in assets.iterdir()]
    for stem, ext, mime in [
        ("index", "js", "text/javascript"),
        ("index", "css", "text/css"),
        ("source-sans-3-latin-wght-normal", "woff2", "font/woff2"),
        ("source-serif-4-latin-wght-normal", "woff2", "font/woff2"),
    ]:
        matches = [n for n in entries if re.fullmatch(rf"{stem}-[\w-]{{8,}}\.{ext}", n, re.ASCII)]
        if len(matches) != 1:
            raise ValueError("Missing or ambiguous build entry; run a clean locked frontend build")
        names["assets/" + matches[0]] = mime
    # Follow Vite's entry graph, NOT an assets/*.js glob. Unreferenced files, maps,
    # the manifest itself and any path outside the hashed asset namespace stay private.
    entry = set(names)
    if (dist / ".vite/manifest.json").exists():
        manifest = json.loads(checked(".vite/manifest.json").read_bytes())
        if manifest["index.html"]["file"] not in entry:
            raise ValueError("Build manifest does not match the entry")
        pending = ["index.html"]
        visited: set[str] = set()
        while pending:
            module = pending.pop()
            if module in visited:
                continue
            visited.add(module)
            spec = manifest[module]
            for name in [spec["file"], *spec.get("css", [])]:
                if not re.fullmatch(r"assets/[\w.-]+-[\w-]{8,}\.(js|css)", name, re.ASCII):
                    raise ValueError("Unexpected build chunk")
                names[name] = "text/javascript" if name.endswith(".js") else "text/css"
            pending.extend(spec.get("imports", []))
            pending.extend(spec.get("dynamicImports", []))
    bundle = {"/" + name: (checked(name).read_bytes(), mime) for name, mime in names.items()}
    if hashlib.sha256(bundle["/" + BOUNDARY][0]).hexdigest() != BOUNDARY_SHA256:
        raise ValueError("Unreviewed boundary asset")
    html = bundle["/index.html"][0]
    for path, (body, _) in bundle.items():
        if path.endswith((".js", ".css")):
            if path[1:] in entry and path.encode() not in html:
                raise ValueError("Build index and assets do not match")
            if b"sourceMappingURL=" in body:
                raise ValueError("Rebuild without source maps for the private deployment")
    bundle["/"] = bundle["/index.html"]
    return bundle


def _serve(data: bytes, mime: str, immutable: bool) -> Callable[[], Response]:
    def resource() -> Response:
        return Response(
            data,
            media_type=mime,
            headers={
                "Cache-Control": "private, max-age=31536000, immutable"
                if immutable
                else "private, no-cache"
            },
        )

    return resource


def production_app() -> FastAPI:
    app = create_app(production=True)
    for path, (data, mime) in public_bundle(DIST).items():
        app.add_api_route(
            path,
            _serve(data, mime, path.startswith("/assets/")),
            methods=["GET", "HEAD"],
            include_in_schema=False,
        )
    app.add_middleware(
        TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"], www_redirect=False
    )

    @app.middleware("http")
    async def headers(request: Request, next_handler: RequestResponseEndpoint) -> Response:
        response = await next_handler(request)
        response.headers.setdefault("Cache-Control", "no-store")
        response.headers.update(
            {
                "Content-Security-Policy": CSP,
                "X-Content-Type-Options": "nosniff",
                "X-Frame-Options": "DENY",
                "Referrer-Policy": "strict-origin-when-cross-origin",
                "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
                "Cross-Origin-Resource-Policy": "same-origin",
            }
        )
        return response

    return app
