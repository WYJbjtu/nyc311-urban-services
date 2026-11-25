"""Immutable authority for the reviewed ten-month campaign (never a caller-supplied cap)."""

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from etl.acquisition_budget import LEDGER, LIMIT

ROOT = Path(__file__).resolve().parents[1]
PRIVATE = LEDGER.parent
PLAN = ROOT / "docs/evidence/scale-month-plan.json"
PLAN_SHA = "84cb902d872752be01f881d287948a3776946838c2dae5a598038481cae45f4c"
PILOT = ROOT / "docs/evidence/ingestion.json"
PILOT_SHA = "a431cbb308fc8f7e04bf6d78d3e6d510de23ce7fc4e414fd6e70dc6e77de4ef9"
MONTHS = tuple(f"2025-{n:02}-01" for n in range(1, 12))
PAGE_SIZE = 6000
MONTH_BYTES = 192 * 1024**2


def pinned(path: Path, sha: str) -> dict:
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != sha:
        raise ValueError("reviewed evidence changed")
    return json.loads(data)


@dataclass(frozen=True)
class Month:
    index: int

    def __post_init__(self) -> None:
        if type(self.index) is not int or not 0 <= self.index < 10:
            raise ValueError("not an approved month")

    @property
    def root(self) -> Path:
        return PRIVATE / MONTHS[self.index][:7]

    def spec(self) -> dict:
        from etl.fetch_nyc311 import BASE, SOURCE, VERSION

        plan = pinned(PLAN, PLAN_SHA)
        start, end = MONTHS[self.index : self.index + 2]
        return dict(
            source=SOURCE,
            endpoint=BASE,
            version=VERSION,
            clock="created_date",
            start=start + "T00:00:00",
            end=end + "T00:00:00",
            cap=plan["month_counts"][start],
            page_size=PAGE_SIZE,
            plan_sha256=PLAN_SHA,
            budget=LIMIT,
        )

    def bind(self, root: Path, spec: dict) -> None:
        if root != self.root or root.resolve() != root or spec != self.spec():
            raise ValueError("capture outside campaign authorization")
