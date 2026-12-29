"""HPD publication semantics. Conditions are named sets of exact order codes, not NLP labels."""

import hashlib
import json
import os
import re
from pathlib import Path

from backend.app.local_paths import DATA

ROOT = DATA / "ai/hpd"
START = "2025-01-01"
LEGACY_END = "2025-10-31"


def pinned(root: Path) -> tuple[Path, str | None, str, str]:
    """Pin one immutable receipt for the life of the server. No DB work on import."""
    if os.getenv("CITYQUERY_RESEARCH") != "1":
        return root, None, LEGACY_END, LEGACY_END
    if not (root / "research.json").exists():
        return root / "unavailable", None, START, START
    pointer = json.loads((root / "research.json").read_bytes())
    key = pointer["active"]
    if key != "legacy" and not re.fullmatch(r"\d{8}T\d{6}Z", key):
        raise ValueError("Invalid HPD edition pointer")
    target = root if key == "legacy" else root / key
    if target.resolve() != target or (target / "accepted.sqlite").is_symlink():
        raise ValueError("HPD edition must be local")
    raw = (target / "accepted.json").read_bytes()
    if hashlib.sha256(raw).hexdigest() != pointer["sha256"]:
        raise ValueError("HPD receipt integrity failure")
    if key == "legacy":
        return target, pointer["sha256"], LEGACY_END, LEGACY_END
    receipt = json.loads(raw)
    if receipt["edition"] != key or not START <= receipt["complete_through"] <= receipt["last"]:
        raise ValueError("Inconsistent HPD coverage")
    return target, pointer["sha256"], receipt["complete_through"], receipt["last"]


DIRECTORY, RECEIPT_SHA, END, LAST = pinned(ROOT)

# First three sets are HPD's examples in Column Information / OrderNumber.
# Plumbing is a selected plumbing/fixture subset, NOT the entire drainage category.
ORDERS = {
    "heat": ("664", "666", "964", "966"),
    "hot_water": ("670", "970"),
    "mold": ("550",),
    "leaks": ("507", "578", "579", "583", "594", "807", "878", "879", "883", "894"),
    "plumbing": (
        "591",
        "592",
        "593",
        "594",
        "595",
        "596",
        "597",
        "598",
        "891",
        "892",
        "893",
        "894",
        "895",
        "896",
        "897",
        "898",
    ),
    "pests": ("566", "567", "568", "569", "570", "866", "867", "868", "869", "870"),
}
ORDERS["heat_hot_water"] = ORDERS["heat"] + ORDERS["hot_water"]
CLASSES = {
    "A": "non-hazardous",
    "B": "hazardous",
    "C": "immediately hazardous",
    "I": "informational notice/order, often administrative, not a severity level",
}
CATALOG = {
    "identity": "NYC HPD wvxf-dwi5 + kj4p-ruqc; housing actions only, not 311 agency filters",
    "grain": f"One ViolationID by NOV sent date {START} through {LAST}, inclusive. "
    f"Complete months through {END}; later dates are provisional. Includes reissues "
    "(possibly old inspections); not approval, inspection or unique incident. Annual filings "
    "(e.g., bedbug reporting order 1507) are not physical inspection findings.",
    "classes": CLASSES,
    "conditions": ORDERS,
    "categories": "HPD Order Number worksheet, e.g. MAINTENANCE, HEAT AND HOT WATER "
    "(broader than condition heat_hot_water: includes boiler access), WATER SUPPLY, "
    "SEWERS AND DRAINAGE, LEAD-BASED PAINT, EXTERMINATION & RODENT ERADICATION, "
    "EGRESS, PAINTING, CLEANING. Discover with group_by:[category].",
    "status": "Open or Close when acquired for this issuance cohort only. Not open inventory, "
    "not historical status; neither physical correction nor current defects are established.",
    "relationships": {
        "nyc311": "Compare aggregate reporting to enforcement, never pair records. "
        "Different selection, inspections, enforcement intensity and dates.",
        ("acs1_2025" if os.getenv("CITYQUERY_RESEARCH") == "1" else "acs5_2024"): (
            "Fixed NYC/borough ACS units or residents, not HPD membership or district units."
        ),
        "ghcnd": "Compare matching period/area context only. Weather on issuance need not be "
        "weather at inspection or when a condition began.",
    },
    "limits": "District via HPD building file; covered = active Building records at acquisition, "
    "not all buildings or historical stock. Multiple violations per building; not households.",
}
