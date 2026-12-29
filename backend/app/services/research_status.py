"""Local catalogue of accepted editions. No request locations or market values."""

import json
from functools import cache

from backend.app.db.edition import accepted
from backend.app.local_paths import DATA

AI = DATA / "ai"


def records() -> dict:
    _, meta = accepted()
    return dict(
        id="311",
        edition=meta["edition"],
        count=meta["count"],
        first=meta["first"],
        last=meta["last"],
        published=meta["published"],
        acquired=meta["acquired"],
        last_refresh=meta["accepted_at"],
        complete_through=meta["complete_through"],
        complete=meta["complete_months"],
        partial=meta["partial_months"],
        missing=meta["missing"],
        metrics=["requests", "closed share", "median eligible closure hours", "category mix"],
        geographies=["NYC", "borough", "reported district", "DCP 25D local review"],
        notes=[
            "NYC Open Data · creation date (New York), not the closure date.",
            "Final observed day provisional. Source revision clock is rowsUpdatedAt.",
            "No precise locations; neighborhood results are local and suppressed below threshold.",
        ],
    )


def survey() -> dict:
    from backend.app.ai.acs_metrics import MEASURES

    data = json.loads((AI / "acs/accepted.json").read_bytes())
    start, end = data["period"]
    return dict(
        id="acs5",
        edition=data["source_fingerprint"],
        count=data["quality"]["cells"],
        sqlite_bytes=data["sqlite_bytes"],
        first=start,
        last=end,
        published="2026-01-29",
        complete_through=end,
        acquired=max(row["retrieved"] for row in data["artifacts"]),
        metrics=list(MEASURES),
        geographies=["NYC", "five counties", "2,327 tracts", "CDTA crosswalk"],
        missing=[],
        notes=[
            "Census ACS five-year survey, 90% MOEs. No 2025 annual tracts.",
            "Statistical use only. Do not identify households or individuals.",
        ],
    )


def geography() -> dict:
    geo = json.loads((AI / "acs-geo/accepted.json").read_bytes())
    return dict(
        id="geography",
        edition=geo["edition"],
        count=len(geo["areas"]),
        first=None,
        last=None,
        complete_through=None,
        published=None,
        acquired=max(row["retrieved"] for row in geo["sources"]),
        metrics=["point assignments", "tract crosswalk"],
        geographies=["district", "NTA", "tract", "CDTA"],
        missing=[],
        notes=[
            "Fixed DCP boundary reference; count is CDTA polygons. Not a time series.",
            "Reported community boards and assigned districts are separate.",
        ],
    )


@cache
def datasets() -> list[dict]:
    from backend.app.ai import acs_store, housing_store, rentals, weather_store

    hpd = housing_store.research_status()
    # Only count the shared HPD file once. Keep raw captures and archived versions out
    # of the database footprint, and never expose the local paths in the catalogue.
    hpd["sqlite_bytes"] = housing_store.STORE.stat().st_size
    annual = acs_store.research_status()
    annual["sqlite_bytes"] = acs_store.annual_snapshot()[1]["sqlite_bytes"]
    inventory = dict(
        id="buildings",
        edition=hpd["edition"],
        count=hpd["buildings"],
        first=None,
        last=None,
        complete_through=None,
        published=hpd["inventory_published"],
        acquired=hpd["inventory_acquired"],
        metrics=["buildings"],
        geographies=hpd["geographies"],
        missing=[],
        notes=[
            "HPD inventory snapshot, not the building population at past dates.",
            "Local detail. Aggregate reporting only.",
        ],
    )
    market = rentals.research_status()
    climate = weather_store.research_status()
    items = [
        records(),
        hpd,
        inventory,
        climate,
        annual,
        survey(),
        *market,
        geography(),
    ]
    metro = next((r.get("fmr") for r in market if r["id"] == "hud"), None)
    if metro:
        items.append(
            dict(
                metro,
                id="fmr",
                complete_through=metro["last"],
                metrics=["FMR"],
                geographies=["New York, NY HUD Metro FMR Area"],
                notes=[
                    "Revised FY2025 effective April 28, then FY2026. Not ZIP-level rents.",
                    "HUD PD&R gross rent standards, not a local voucher entitlement.",
                ],
            )
        )
    return [
        dict(
            item,
            last_refresh=item.get("last_refresh") or item.get("refreshed_at") or item["acquired"],
            partial=item.get("partial", []),
            available=True,
        )
        for item in items
    ]


def status() -> dict:
    image, meta = accepted()
    file = image.parent / "measurements.json"
    report = json.loads(file.read_bytes()) if file.exists() else {}
    lab = dict(
        storage_bytes=meta["bytes"],
        transfer_bytes=meta["raw_bytes"],
        pages=meta["pages"],
        baseline=meta["baseline"],
        spatial=meta["spatial"],
        reconciliation=meta["predecessor"],
        controls=meta["controls"],
        measured=report.get("queries", []) if report.get("edition") == meta["edition"] else [],
    )
    return dict(datasets=datasets(), lab=lab)
