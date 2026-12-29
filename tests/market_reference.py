"""Phase 2D expectations from local archives. Keep amounts out of source control."""

import json
import sqlite3
from contextlib import closing
from decimal import Decimal
from functools import cache

from backend.app.ai import housing_store, profiles, rentals
from backend.app.ai.decisions import Reply
from backend.app.ai.housing_catalog import END, START
from backend.app.db.edition import research
from backend.app.schemas.geography import BOROUGHS
from scripts.market_verify import crosscheck


@cache
def _records() -> list[dict]:
    receipt, _ = rentals.edition("market")
    path = rentals.ROOT / "market" / receipt["path"]
    # Re-read and verify every monthly cell against the original seven files
    # independently of the application's selectors, arithmetic and renderer.
    crosscheck(path.parent)
    return json.loads(path.read_bytes(), parse_float=Decimal)


def series(label: str, beds: int | None = None, metric: str = "asking") -> dict:
    (record,) = (
        row
        for row in _records()
        if row["label"] == label and row["bedrooms"] == beds and row["metric"] == metric
    )
    return record


def amount(
    label: str, beds: int | None = None, metric: str = "asking", month: str = "2026-11"
) -> Decimal:
    return Decimal(series(label, beds, metric)["values"][month])


def check_share(text: str) -> None:
    share = amount("Morningside Heights", 2) / 2
    gap = abs(share - 2000)
    assert f"${share:,.2f}" in text and f"${gap:,.2f}" in text


def check_borough_comparison(reply: Reply) -> None:
    """Check the two displayed pairs against independent market, HPD and ACS reads."""
    (housing,) = reply.housing
    assert (housing.query.start, housing.query.end_inclusive) == (START, END)
    acs, _ = profiles.snapshot("acs1_2025" if research() else "acs5_2024")
    with (
        closing(
            sqlite3.connect(housing_store.STORE.as_uri() + "?mode=ro&immutable=1", uri=True)
        ) as hpd,
        closing(sqlite3.connect(acs.as_uri() + "?mode=ro&immutable=1", uri=True)) as census,
    ):
        totals = dict(
            hpd.execute(
                """
            SELECT boroid, count(*) FROM violations
            WHERE ordernumber IN ('664', '666', '964', '966')
            AND novissueddate BETWEEN ? AND ? GROUP BY boroid
        """,
                (START, END),
            )
        )
        units = dict(
            census.execute("SELECT geoid, estimate FROM estimates WHERE variable = 'B25001_001'")
        )
    rates = {
        borough: 1000 * totals[code] / units[profiles.GEOIDS[borough]]
        for code, borough in enumerate(BOROUGHS, 1)
    }
    for row in housing.rows:
        assert row.metrics["per_1000_units"] == rates[row.borough]
    candidates = sorted(BOROUGHS, key=lambda borough: amount(borough, 2))
    for borough in candidates[:2]:
        inventory = amount(borough, 2, "inventory")
        assert f"{inventory:,.0f} / {rates[borough]:,.2f}" in reply.answer
