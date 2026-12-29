"""Dependency order for compound read and hypothetical calculation proposals."""

from collections.abc import Callable

import pytest

from backend.app.ai.calculation import Calculation, calculate
from backend.app.ai.decisions import Ask
from backend.app.ai.grounding import bind
from backend.app.ai.semantic import InvalidAction, Query
from tests.test_analyst import agent, fixture
from tests.test_analyst import synthetic as synthetic


def test_scalar_chain_does_not_erase_database_provenance() -> None:
    t = fixture(Query())
    measured = calculate(Calculation(op="sum", args=["E1.total"]), [t], "C1")
    prior = calculate(Calculation(op="divide", args=[105, 7]), [], "C2")
    for args in (["C1", 2], ["C3", 2], ["C4", 2], ["E1.total", "C2"]):
        with pytest.raises(InvalidAction):
            calculate(Calculation(op="sum", args=args), [t], "C3", previous=[measured, prior])
    result = calculate(Calculation(op="multiply", args=["C2", 2]), [], "C3", previous=[prior])
    assert result.args == [15, 2] and not result.refs
    assert bind("The observed total was [C3].", [t], calculations=[result]).rejected


@pytest.mark.anyio
async def test_chained_hypothesis_is_calculated_in_one_round(synthetic: Callable) -> None:
    service = agent(
        dict(
            goals=["discussion"],
            calculations=[
                dict(op="divide", args=[180, 3]),
                dict(op="subtract", args=[100, "C1"]),
                dict(op="multiply", args=["C2", 5]),
            ],
            answer="Under those assumptions: [C1] each, saving [C2] each time and [C3] in all.",
        )
    )
    r = await service.run(
        Ask(
            message="Hypothetically, split 180 by 3 instead of 100 each, five times. What's saved?"
        ),
        synthetic,
    )
    assert [c.value for c in r.calculations] == [60, 40, 200]
    assert "200" in r.answer and r.execution.model_calls == 1
    assert r.execution.timeline[-1]["inputs"] == ["C2"]


@pytest.mark.anyio
async def test_read_and_difference_in_one_batch(synthetic: Callable) -> None:
    service = agent(
        dict(
            goals=["volume"],
            queries=[dict(group_by=["borough"])],
            calculations=[dict(op="subtract", args=["E1.1.count", "E1.2.count"])],
        ),
        dict(
            goals=["volume"],
            answer="Counts: [E1.1.count] and [E1.2.count]. Difference: [C1].",
            sources=["E1"],
        ),
    )
    r = await service.run(Ask(message="Give counts by borough and the difference."), synthetic)
    assert r.calculations[0].value == 6 and "6" in r.answer
    assert service.provider.seen[-1].calculations[0].refs == ["E1.1.count", "E1.2.count"]
    assert not r.execution.repairs
