"""Build the offline public name directory. No conversational input, addresses or 311 data."""

import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import httpx
from pyproj import Transformer
from shapely import Geometry, prepare, transform, union_all
from shapely.geometry import Point, shape

from backend.app.local_paths import DATA
from backend.app.schemas.geography import BOROUGHS, DISTRICTS
from scripts.acs_geography import ARCHIVES, RAW, shapes

OUT = DATA / "ai/refinement/discovery"
SOURCES = {
    "t95h-5fsr": (
        "placeid,complexid,feature_name,boroughcode,facility_type,facility_domains,the_geom",
        """(facility_type=2 and facility_domains='7') or (facility_type=3 and facility_domains='4')
        or (facility_type=10 and facility_domains='1' and feature_name like '%HOSPITAL%')
        or feature_name like '%CITY HALL' or feature_name like '%BOROUGH HALL'
        or feature_name like '%MUSEUM%' or feature_name like '%BOTANICAL GARDEN'
        or feature_name like '%LIBRARY' or feature_name like '% STADIUM'
        or feature_name like '% COURTHOUSE' or feature_name like '% FERRY TERMINAL'""",
        "2ae003bb7adf1e18e89fb1f13f2536a98a068bef4b6479400da1022ecdeaf059",
    ),
    "ji82-xba5": (
        "uid,facname,borocode,latitude,longitude,cd,facgroup,factype",
        """(facgroup='HIGHER EDUCATION' and factype!='UNIVERSITY RESIDENTIAL STRUCTURE')
        or facsubgrp in ('MUSEUMS','COURTHOUSES AND JUDICIAL','PUBLIC LIBRARIES')
        or factype in ('HOSPITAL','ACUTE CARE HOSPITAL','FERRY LANDING','FERRY TERMINAL',
        'CRUISE TERMINAL','STATE PARK','ZOO','BOTANICAL','BUS STATION','PANYNJ BUS TERMINAL')""",
        "988703de237661e2fa0ee0f69967336320411c261d09d2f6551dde777949937a",
    ),
    "enfh-gkve": (
        "gispropnum,signname,name311,borough,multipolygon",
        """retired=false and typecategory in ('Nature Area','Community Park','Flagship Park',
        'Historic House Park','Neighborhood Park','Garden','Playground',
        'Recreational Field/Courts')""",
        "21eab5879c97723b8a314badfe0eaf1d8ee923ed6f35304d1e1e88b614dc7263",
    ),
}


def records(dataset: str) -> list[dict]:
    fields, condition, digest = SOURCES[dataset]
    path = OUT / f"{dataset}-sites.json"
    if not path.exists():
        response = httpx.get(
            f"https://data.cityofnewyork.us/resource/{dataset}.json",
            params={
                "$select": fields,
                "$where": " ".join(condition.split()).replace(", '", ",'"),
                "$order": fields.split(",")[0],
                "$limit": 5000,
            },
            timeout=60,
        )
        response.raise_for_status()
        path.write_bytes(response.content)
    raw = path.read_bytes()
    rows = json.loads(raw)
    if hashlib.sha256(raw).hexdigest() != digest or not 0 < len(rows) < 5000:
        raise ValueError(f"Review changed or truncated official source: {dataset}")
    return rows


def verified(layer: str) -> list[tuple[dict, Geometry]]:
    base, digest = ARCHIVES[layer]
    if hashlib.sha256((RAW / (Path(base).name + "_25d.zip")).read_bytes()).hexdigest() != digest:
        raise ValueError(f"Unexpected DCP release: {layer}")
    return list(shapes(layer))


def public_name(label: str) -> bool:
    # Some public directories put a street address or a residence in the name field.
    return not re.search(
        r"\b(?:residen\w+|apartment\w*|dorm\w*|quarters|security|guard|pump|boiler|"
        r"parking|garage|generator|staff house|presidents (?:house|res)|childrens center)\b|"
        r"\b\d+\s+(?:[\w.]+\s+){0,3}(?:st|street|av|ave|avenue|broadway|place|pl|sq|square)\b",
        label,
        re.I,
    )


def title(label: str) -> str:
    words = label.split()
    return " ".join(
        w
        if w in {"CUNY", "SUNY", "NYU", "NYC", "NY", "LIU", "BMCC", "VA"}
        else w.lower()
        if i and w in {"OF", "AND", "THE", "FOR", "AT"}
        else w.title().replace("'S", "'s")
        for i, w in enumerate(words)
    )


def build() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    districts = {r["BoroCD"]: g for r, g in verified("district")}
    ntas = verified("nta")
    if len(districts) != 71 or not DISTRICTS.keys() <= districts.keys() or len(ntas) != 262:
        raise ValueError("Incomplete DCP 25D layers")
    prepare(list(districts.values()))
    project = Transformer.from_crs(4326, 2263, always_xy=True).transform
    unproject = Transformer.from_crs(2263, 4326, always_xy=True).transform
    directory = []
    skipped = Counter()

    # Use a regular district as a *side*, never as the containing area of an airport.
    # A shared edge (not a corner or distance to the centroid) identifies the sides.
    sides = {}
    for code, geometry in districts.items():
        if code in DISTRICTS:
            continue
        labels = {}
        for cd in DISTRICTS:
            if cd // 100 != code // 100:
                continue
            border = geometry.intersection(districts[cd])
            if border.length <= 0:
                continue
            # NTA and district outlines differ slightly. Name the leading residential
            # NTAs on this side of the edge, not a neighboring CD across the street.
            strip = border.buffer(100 * 3937 / 1200).intersection(districts[cd])
            neighbors = sorted(
                (
                    (strip.intersection(g).area, r["NTAName"])
                    for r, g in ntas
                    if r["NTAType"] == "0" and r["BoroCode"] == code // 100 and g.intersects(strip)
                ),
                reverse=True,
            )
            names = [name for area, name in neighbors if area > strip.area * 0.05]
            labels[cd] = (border.length, ", ".join(names[:2]))
        sides[code] = dict(sorted(labels.items(), key=lambda x: -x[1][0]))

    def add(
        name: str,
        borough: int,
        kind: str,
        source: str,
        ref: str,
        geom: Geometry,
        aliases: tuple[str, ...] = (),
        expected: int | None = None,
    ) -> None:
        if not public_name(name) or not geom.is_valid or geom.is_empty:
            skipped["name or geometry"] += 1
            return
        if kind == "point":
            codes = [cd for cd, polygon in districts.items() if polygon.covers(geom)]
            if len(codes) != 1 or (expected is not None and codes[0] != expected):
                skipped["nonunique or conflicting district"] += 1
                return
        else:
            overlaps = sorted(
                (
                    (polygon.intersection(geom).area / geom.area, cd)
                    for cd, polygon in districts.items()
                    if polygon.intersects(geom)
                ),
                reverse=True,
            )
            # Ignore overlay slivers; keep substantive cross-district contexts separate.
            codes = [cd for share, cd in overlaps if share >= 0.01]
            if not codes or sum(x[0] for x in overlaps) < 0.5:
                skipped["insufficient land overlap"] += 1
                return
        if any(cd // 100 != borough for cd in codes):
            skipped["borough mismatch"] += 1
            return
        primary = codes[0]
        nearby = []
        district = None
        if primary in sides:
            if (
                kind == "area"
                and source == "DCP 25D NTA"
                and overlaps[0][0] >= 0.5
                and overlaps[0][0] * geom.area >= districts[primary].area * 0.5
            ):
                # DCP names the feature through its NTA. Use the actual special district
                # for edge contacts, not the slightly different statistical outline.
                geom = districts[primary]
                nearby = list(sides[primary])
                detail = "; ".join(
                    f"CD {cd % 100}" + (f" ({label})" if label else "")
                    for cd, (_, label) in sides[primary].items()
                )
                context = "Special area, no regular CD."
                if detail:
                    context += f" Separate bordering contexts: {detail}."
            else:
                nearby = sorted(
                    (
                        cd
                        for cd in DISTRICTS
                        if cd // 100 == borough
                        and districts[cd].distance(geom) <= 1000 * 3937 / 1200
                    ),
                    key=lambda cd: districts[cd].distance(geom),
                )
                context = "Special area. Nearby CDs are separate contexts, not its district."
        elif len(codes) > 1:
            nearby = [cd for cd in codes if cd in DISTRICTS]
            context = "Multiple areas. Listed regular CDs in descending overlap; use separately."
        else:
            district = primary
            context = (
                "Representative point only, not a footprint."
                if kind == "point"
                else "Broader district context, not the same boundary."
            )
        # Some coastal parks contain water outside DCP's shoreline-clipped land.
        # Keep the weather reference on the same land as the supported district.
        anchor = (
            geom.intersection(districts[district]).representative_point()
            if (district and kind != "point")
            else geom.representative_point()
        )
        directory.append(
            {
                "name": name,
                "borough": BOROUGHS[borough - 1],
                "kind": kind,
                "district": district,
                "nearby": nearby,
                "note": f"{source}. {context}"
                if source.startswith("DCP 25D")
                else f"{source} × DCP 25D. {context}",
                "anchor": [round(v, 7) for v in unproject(anchor.x, anchor.y)],
                "aliases": [v for v in aliases if public_name(v)],
                "reference": ref,
            }
        )

    # Use official NTA components as search keys, e.g. both halves of a split
    # neighborhood. A component of a compound NTA is an approximation, not a polygon.
    groups = defaultdict(list)
    for r, g in ntas:
        name, boro, key = r["NTAName"], r["BoroCode"], r["NTA2020"]
        if r["NTAType"] == "0":
            add(name, boro, "neighborhood", "DCP 25D NTA", key, g)
            # A hyphen inside a single directional name may be lexical rather than
            # a separator. Retain the full stem for repeated East/West equivalents.
            parts = re.split(r"-(?=[A-Z])", name)
            if re.fullmatch(r"\w+-\w+ \(\w+\)", name):
                parts = [name]
            for part in parts:
                base = re.sub(r" \(\w+\)$", "", part)
                if base != name:
                    groups[(boro, base)].append((key, g))
        else:
            aliases = ()
            if r["NTAType"] == "8":
                short = r["NTAAbbrev"]
                aliases = (short, short + " Airport", short + " International Airport")
            add(name, boro, "area", "DCP 25D NTA", key, g, aliases)
    for (boro, name), parts in groups.items():
        add(
            name,
            boro,
            "neighborhood",
            "DCP 25D broader NTA proxy",
            "+".join(key for key, _ in parts),
            union_all([g for _, g in parts]),
        )

    for row in records("enfh-gkve"):
        polygon = transform(shape(row["multipolygon"]), project, interleaved=False)
        add(
            row["signname"],
            "MXBQR".index(row["borough"]) + 1,
            "area",
            "NYC Parks",
            row["gispropnum"],
            polygon,
            (row["name311"],),
        )
    complexes = defaultdict(set)
    for row in records("t95h-5fsr"):
        name = title(row["feature_name"])
        point = transform(shape(row["the_geom"]), project, interleaved=False)
        if key := row.get("complexid"):
            complexes[key].update(cd for cd, poly in districts.items() if poly.covers(point))
        add(name, int(row["boroughcode"]), "point", "OTI CommonPlace", row["placeid"], point)
    for row in records("ji82-xba5"):
        name = title(row["facname"])
        if re.search(r"\([^()]+-[^()]+\)", name):
            skipped["combined institutions"] += 1
            continue  # A single FacDB row can name two different campuses.
        if row["facgroup"] == "LIBRARIES" and "Library" not in name:
            name += " Library"
        if row["facgroup"] == "TRANSPORTATION" and not re.search(r"Ferry|Terminal|Station", name):
            skipped["unqualified dock"] += 1
            continue  # Docks sometimes bear an unqualified neighborhood name.
        point = Point(project(float(row["longitude"]), float(row["latitude"])))
        add(
            name,
            int(row["borocode"]),
            "point",
            "DCP FacDB",
            row["uid"],
            point,
            expected=int(row["cd"]),
        )
    raw = json.dumps(directory, ensure_ascii=False, separators=(",", ":")).encode()
    temp = OUT / "directory.tmp"
    temp.write_bytes(raw)
    temp.replace(OUT / "directory.json")
    (OUT / "complex-districts.json").write_text(
        json.dumps({key: sorted(codes) for key, codes in complexes.items()}, sort_keys=True)
    )
    print(len(directory), Counter(row["kind"] for row in directory), skipped)
    print("Index SHA-256", hashlib.sha256(raw).hexdigest())


if __name__ == "__main__":
    build()
