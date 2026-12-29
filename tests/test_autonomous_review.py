"""Admission is independent of a no-lookup instruction. Compare verified observations only."""

import pytest

from backend.app.ai.decisions import Brief, Context, Decision, Reply
from backend.app.ai.meaning import no_lookup
from backend.app.ai.privacy import public_question
from backend.app.ai.provider import LiveError
from backend.app.ai.semantic import InvalidAction
from backend.app.ai.study_review import (
    reliability_comparisons,
    restore_transit_findings,
    review_studies,
    study_text,
)
from backend.app.ai.transit_tools import Transit, TransitResult, TransitRow
from tests.test_presentation import trace


@pytest.mark.parametrize("phrase", ["不要查数据库", "请不用查询数据库", "别访问数据库"])
def test_arithmetic_no_lookup_request(phrase: str) -> None:
    message = f"假设，{phrase}：每月 3600 美元，三人各付多少？"
    assert public_question(message) and no_lookup(message)
    assert Brief(question=message, context=Context(), objectives=[], evidence=[]).payload("test")


@pytest.mark.parametrize(
    "suffix",
    [
        "的连接串",
        "，另一个数据库",
        "，密码示例",
        "，逐条记录",
        "：SELECT * FROM x",
        "：我住在１２３ Example Street",
        "。40.72, -73.96",
        "：API_KEY",
        "：\t不要查数据库。",
        "，下载文件",
    ],
)
def test_no_lookup_cannot_launder_sensitive_content(suffix: str) -> None:
    message = "不要查数据库" + suffix
    assert not public_question(message)
    with pytest.raises(LiveError, match="disclosure"):
        Brief(question=message, context=Context(), objectives=[], evidence=[]).payload("test")


def reliability() -> list[TransitResult]:
    return [
        TransitResult(
            id=f"T{i}",
            date="2026-04-01 – 2026-04-30",
            edition="synthetic",
            note="",
            query=Transit(
                operation="history", kind="reliability", metric=metric, route=route, mode="subway"
            ),
            checked=1,
            rows=[
                TransitRow(
                    label="2026-04-01",
                    period="peak",
                    mode="subway",
                    routes=[route],
                    metrics={field: value},
                )
            ],
        )
        for i, (route, metric, field, value) in enumerate(
            [
                ("2", "cjtp", "cjtp_pct", 85.1),
                ("6", "cjtp", "cjtp_pct", 80.3),
                ("2", "wait", "wait_min", 1.6),
                ("6", "wait", "wait_min", 1.2),
            ],
            1,
        )
    ]


@pytest.mark.parametrize("zh", [False, True])
def test_restore_only_missing_verified_comparisons_once(zh: bool) -> None:
    data = reliability()
    d = Decision(
        goals=["transit", "comparison"],
        answer="Line 2: [T1.1.cjtp_pct]. It took 987 minutes. Check alerts before leaving.",
        sources=[t.id for t in data],
    )
    reply, feedback = review_studies(d, trace(*d.goals), [], [], False, zh, transit=data)
    assert reply.status == "partial" and not feedback
    assert "987" not in reply.answer and reply.answer.endswith("Check alerts before leaving.")
    assert ("最高: 2" if zh else "Highest: 2") in reply.answer
    assert ("最短: 6" if zh else "Shortest: 6") in reply.answer
    assert len(set(reply.study_references)) == reply.execution.checked_metrics == 4
    before = reply.model_copy(deep=True)
    restore_transit_findings(reply, zh)
    assert before == reply


def test_ambiguity_and_rounding_do_not_create_a_winner() -> None:
    data = reliability()[2:]
    reply = Reply(status="partial", answer="", execution=trace("transit"), transit=data)
    data[0].rows[0].metrics["wait_min"] = 1.20001
    lines, _ = reliability_comparisons(reply, False)
    assert "Joint shortest at shown precision: 2, 6" in lines[0]
    for key, value in (("edition", "old"), ("checked", 2), ("date", "2026-03")):
        changed = reply.model_copy(deep=True)
        setattr(changed.transit[0], key, value)
        assert reliability_comparisons(changed, False) == ([], [])
    for key, value in (
        ("period", "offpeak"),
        ("mode", "bus"),
        ("label", "2026-05-01"),
        ("metrics", {"wait_min": None}),
        ("routes", ["6"]),
    ):
        changed = reply.model_copy(deep=True)
        setattr(changed.transit[0].rows[0], key, value)
        assert reliability_comparisons(changed, True) == ([], [])


def test_direction_check_is_independent_of_read_batching() -> None:
    data = reliability()
    text = "Line 2 had [T1.1.cjtp_pct] higher than [T2.1.cjtp_pct] on line 6."
    assert study_text(text, [], transit=data)[0].endswith("on line 6.")
    with pytest.raises(InvalidAction, match="Reversed ordering"):
        study_text(text.replace("higher", "lower"), [], transit=data)
    for bad in ("[T2.1.cjtp_pct] on line 6.7.", "[T2.1.cjtp_pct] on line 6 minutes."):
        with pytest.raises(InvalidAction):
            study_text(bad, [], transit=data)
    reply = Reply(status="success", answer=text, execution=trace("transit"), transit=data)
    restore_transit_findings(reply, False)
    assert reply.answer == text
