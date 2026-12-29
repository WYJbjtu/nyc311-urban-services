"""Package existing, pinned DCP and OTI geography for the research resolver. Offline only."""

import hashlib
import json
import re
from collections import defaultdict

from backend.app.ai.discovery import DIRECTORY, REVIEWED, _key
from backend.app.schemas.geography import DISTRICTS
from scripts.public_discovery import OUT, SOURCES, verified


def build() -> bytes:
    geometry = {str(row["BoroCD"]): shape.wkb_hex for row, shape in verified("district")}
    directory = DIRECTORY.read_bytes()
    oti = (OUT / "t95h-5fsr-sites.json").read_bytes()
    if (hashlib.sha256(directory).hexdigest(), hashlib.sha256(oti).hexdigest()) != (
        REVIEWED,
        SOURCES["t95h-5fsr"][2],
    ):
        raise ValueError("Unexpected public directory edition")
    memberships = {r["placeid"]: r["complexid"] for r in json.loads(oti) if r.get("complexid")}
    # Use only members admitted to the existing public directory (not dorms, etc.).
    # Member points are evidence of separate sites, NOT campus area weights or outlines.
    groups = defaultdict(list)
    for place in json.loads(directory):
        ref = place["reference"]
        if (
            ref in memberships
            and place["note"].startswith("OTI CommonPlace")
            and place["district"] in DISTRICTS
        ):
            groups[memberships[ref]].append(place)
    complexes = {}
    for sites in groups.values():
        codes = sorted({s["district"] for s in sites})
        if len(codes) <= 1 or len({cd // 100 for cd in codes}) > 1:
            continue
        for site in sites:
            name = _key(site["name"]).removesuffix(" bldg")
            if re.search(r"\b(?:university|college(?: of .+)?|main campus)$", name) or (
                site["name"].isupper() and " " not in name
            ):
                complexes[name] = codes
    return json.dumps({"districts": geometry, "complexes": complexes}, sort_keys=True).encode()


def main() -> None:
    data = build()
    path = OUT.parents[1] / "phase2c/geo/boundaries.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_bytes(data)
    temporary.replace(path)
    print(path.name, len(data), hashlib.sha256(data).hexdigest())
    print("Cross-district member contexts:", json.loads(data)["complexes"])


if __name__ == "__main__":
    main()
