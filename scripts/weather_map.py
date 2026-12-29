"""Produce a static, offline map of public station metadata, not service locations."""

import json
from html import escape
from pathlib import Path

from pyproj import Transformer
from shapely.geometry import shape

from backend.app.ai.datasets import Study
from backend.app.ai.weather import analyze

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    study = analyze(Study(operation="coverage"), "map", None)
    if not study.stations:
        raise ValueError("No published edition")
    project = Transformer.from_crs(4326, 32618, always_xy=True)
    locations = [project.transform(s.lon, s.lat) for s in study.stations]
    left = min(x for x, _ in locations)
    top = max(y for _, y in locations)
    scale = min(
        808 / (max(x for x, _ in locations) - left), 640 / (top - min(y for _, y in locations))
    )

    def screen(x: float, y: float) -> tuple[float, float]:
        return (x - left) * scale + 46, (top - y) * scale + 82

    regions = json.loads((ROOT / "frontend/public/geography/nyc-districts.geojson").read_text())
    body = []
    for feature in regions["features"]:
        if feature["properties"]["district"] is not None:
            continue
        g = shape(feature["geometry"]).simplify(0.0007)
        for p in g.geoms if g.geom_type == "MultiPolygon" else [g]:
            pts = [screen(*project.transform(x, y)) for x, y in p.exterior.coords]
            d = " ".join(f"{x:.1f},{y:.1f}" for x, y in pts)
            body.append(f'<polygon points="{d}" fill="#d8ece5" stroke="#68998c"/>')
    for s, pos in sorted(
        zip(study.stations, locations, strict=True), key=lambda pair: bool(pair[0].borough)
    ):
        x, y = screen(*pos)
        label = escape(f"{s.id} · {s.name} · {s.borough or 'external reference'}")
        color = "#006c5d" if s.borough else "#bb561b"
        element = '<circle r="5.5"/>' if s.borough else '<path d="M0 -5L5 0L0 5L-5 0Z"/>'
        ring = '<circle r="8" fill="none" stroke="#303e60"/>' if s.days["TAVG"] else ""
        body.append(
            f'<g transform="translate({x:.2f} {y:.2f})" fill="{color}" stroke="white">'
            f"<title>{label}</title>{element}{ring}</g>"
        )
    count = sum(bool(s.borough) for s in study.stations)
    length = 10000 * scale
    external = len(study.stations) - count
    title = f"NYC and references · {len(study.stations)} GHCN-Daily sites"
    svg = (
        f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 900 795" role="img">
<title>{title}</title>
<rect width="900" height="795" fill="#fafbf8"/>
<g font-family="sans-serif" fill="#1a3532">
<text x="32" y="35" font-size="23" font-weight="bold">{title}</text>
<text x="32" y="60" font-size="15">Jan – Oct 2025 · north up · UTM 18N · NYC DCP</text>
<text x="34" y="746" font-size="14">10 km</text>
<path d="M34 754h{length:.1f}" stroke="#1a3532" stroke-width="3"/>
<text x="34" y="780" font-size="16" fill="#006c5d">● NYC ({count})</text>
<text x="184" y="780" font-size="16" fill="#bb561b">◆ External ({external})</text>
<text x="395" y="780" font-size="16">○ Temperature available (includes derived TAVG)</text>
</g>
"""
        + "\n".join(body)
        + "\n</svg>\n"
    )
    (ROOT / "docs/ai-research/weather-stations.svg").write_text(svg)


if __name__ == "__main__":
    main()
