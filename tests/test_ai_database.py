"""Opt-in SELECTs through the installed Reader only. No scratch DB or migration fixture."""

import os
from functools import partial

import pytest

from backend.app.ai.contracts import Question
from backend.app.ai.fake import Deterministic
from backend.app.ai.orchestrator import ToolCallingStrategy
from backend.app.api.reads import read
from backend.app.db.reader import Reader, create_pool
from backend.app.services import coverage
from evaluation.ai.oracle import VERSION, analytical

pytestmark = [
    pytest.mark.integration,
    pytest.mark.anyio,
    pytest.mark.skipif(
        os.getenv("NYC311_AI_READ_TEST") != "1", reason="requires verified installed edition"
    ),
]


def test_combined_matches_full_month_recount_in_checked_snapshot() -> None:
    pool = create_pool()
    try:
        with Reader(pool).snapshot() as c:
            config = c.exec_driver_sql(
                "SELECT current_setting('transaction_read_only'),"
                "current_setting('transaction_isolation'),current_setting('statement_timeout')"
            ).one()
            assert tuple(config) == ("on", "repeatable read", "5s")
            before = coverage.dataset(c)
            assert before["coverage"]["version"] == VERSION
            assert before["accepted_count"] == 3_022_059
            assert coverage.assistant_dataset(c) == before
    finally:
        pool.dispose()


@pytest.mark.parametrize(
    "message,borough,district,day,label,status",
    [
        (
            "Give me a summary for Bronx District 4 on 2025-10-01.",
            "BRONX",
            204,
            "2025-10-01",
            None,
            "success",
        ),
        (
            "Count Noise - House of Worship requests in Staten Island District 3 on 2025-01-01.",
            "STATEN ISLAND",
            503,
            "2025-01-01",
            "Noise - House of Worship",
            "empty",
        ),
    ],
)
async def test_installed_tie_and_empty(
    message: str, borough: str, district: int, day: str, label: str | None, status: str
) -> None:
    pool = create_pool()
    db = Reader(pool)
    try:
        with db.snapshot() as c:
            truth = analytical(
                c,
                dict(
                    dates=[day, day],
                    tool="get_area_summary",
                    district=district,
                    category_label=label,
                ),
                borough,
            )
        answer = await ToolCallingStrategy(Deterministic()).run(
            Question(message=message), partial(read, None, db)
        )
        e = answer.evidence[-1]
        assert answer.status == status and e.provenance.edition == VERSION
        assert e.scope.model_dump() == truth["scope"] and e.coverage.status == "complete"
        assert e.data.stats.model_dump() == pytest.approx(truth["stats"])
        assert [[r.label, r.count] for r in e.data.items] == truth["items"]
        assert truth["tie_at_cut"] == (status == "success") == any("Tied" in w for w in e.warnings)
    finally:
        pool.dispose()
