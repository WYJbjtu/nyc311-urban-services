"""Local whole-tract contextual areas only; never a match to a reported 311 cohort."""

import hashlib
import json

from backend.app.local_paths import DATA
from backend.app.schemas.geography import DISTRICTS

STORE = DATA / "ai/acs-geo/cdtas.json"
CDTAS_SHA256 = "33a3b5fe9f27c131fb0198218a61cb1ee88f9980dbfc2a915ce49cfbf638bfec"


def cdta_for_district(code: int) -> tuple[str, list[str]] | None:
    """Return DCP's approximate area name and all member GEOIDs, including other counties.

    Keep park/airport and other special areas out of regular district comparisons. A missing
    or unreviewed local edition cannot supply a denominator; do not guess by code prefix.
    """
    if type(code) is not int or code not in DISTRICTS:
        return None
    try:
        data = STORE.read_bytes()
    except OSError:
        return None
    if hashlib.sha256(data).hexdigest() != CDTAS_SHA256:
        return None
    for area in json.loads(data).values():
        if area["district"] == code:
            return area["name"], area["tracts"]
    return None
