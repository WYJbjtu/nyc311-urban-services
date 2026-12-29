"""Presentation tests: slot repairs still use the original evidence checks."""

import pytest

from backend.app.ai.acs_metrics import MEASURES
from backend.app.ai.datasets import Facts, Member, Series, Study, StudyResult
from backend.app.ai.decisions import Decision, Trace
from backend.app.ai.geography import PublicArea, public_areas
from backend.app.ai.grounding import bind
from backend.app.ai.presentation import concise, display_value
from backend.app.ai.profiles import AreaRow, Profile, ProfileResult
from backend.app.ai.semantic import InvalidAction, Query, Row, Table, summarize
from backend.app.ai.study_review import review_studies, study_text


def housing() -> ProfileResult:
    return ProfileResult(
        id="A1",
        edition_sha256="synthetic",
        query=Profile(boroughs=["BROOKLYN"], metrics=["renter_share"]),
        definitions={"renter_share": MEASURES["renter_share"].definition()},
        rows=[
            AreaRow(
                label="Brooklyn",
                geography="county",
                borough="BROOKLYN",
                metrics={"renter_share": 62.69175, "rent": 1821},
            )
        ],
    )


def trace(*goals: str) -> Trace:
    return Trace(run_id="test", model="script", objectives=list(goals))


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        (14.8957, "15"),
        (0.46633, "0.5"),
        (62.69, "63"),
        (80.46, "80"),
        (99.9999, "99.9999"),
        (-0.00321, "-0.003"),
        (0, "0"),
        (100, "100"),
    ],
)
def test_consumer_rounding(source: float, expected: str) -> None:
    assert display_value(source, brief=True, percentage=True) == expected


def test_no_rounded_tie_or_perfect_correlation() -> None:
    peers = (14.8957, 14.9264)
    assert [display_value(x, brief=True, peers=peers) for x in peers] == ["14.9", "14.93"]
    assert display_value(-0.9997, brief=True, correlation=True) == "-0.9997"
    assert not concise("原始数据和计算过程") and not concise("Explain the calculation method")


@pytest.mark.parametrize(
    "slot",
    [
        "[ A1.1.renter_share ]%",
        "【 A1 . 1 . renter_share 】 ％",
        "`[a1.1.renter_share]`",
    ],
)
def test_mixed_slots_echo_once_and_exact_request_preserves_figures(slot: str) -> None:
    source = housing()
    table = Table(id="E1", query=Query(districts=[302]))
    summarize(table, [Row(count=1302)])
    draft = Decision(goals=["demographics"], answer=f"共 [ E1 . total ] 件，租住占比 {slot}。")
    for question, expected in (("租住情况？", "63%"), ("给出精确数字", "62.69175%")):
        reply, feedback = review_studies(
            draft,
            trace("demographics"),
            [],
            [table],
            False,
            True,
            profiles=[source],
            question=question,
        )
        assert not feedback and reply.status == "success"
        assert reply.answer == f"共 1,302 件，租住占比 {expected}。"
        assert reply.references == ["E1.total"] and reply.study_references == ["A1.1.renter_share"]
        assert reply.profiles[0].rows[0].metrics["renter_share"] == 62.69175


@pytest.mark.parametrize(
    "slot",
    [
        "[ A1.1.missing ]%",
        "[ A1.5.renter_share ]",
        "[ A1.1.rent ] %",
        "[ A1.1.renter_share",
        "A1.1.renter_share",
        "［ W1 . 1 . missing ］",
        "[C1]",
    ],
)
def test_unresolved_and_wrongly_scaled_slots_never_render(slot: str) -> None:
    with pytest.raises(InvalidAction):
        study_text(slot, [], [housing()])
    assert bind(f"{slot}。看房时试试热水。", []).text == "看房时试试热水。"


def test_cited_advice_does_not_require_a_numeric_filler() -> None:
    draft = Decision(goals=["discussion"], sources=["A1"], answer="先问清暖气是否含在租金里。")
    for sources, status in ((["A1"], "success"), (["A9"], "partial")):
        draft.sources = sources
        reply, feedback = review_studies(
            draft,
            trace("discussion"),
            [],
            [],
            False,
            True,
            profiles=[housing()],
            question="签约前看什么？",
        )
        assert reply.status == status and bool(feedback) == (status == "partial")
        assert reply.answer == draft.answer and not reply.execution.grounded
    draft.sources = ["A1"]
    draft.answer += "这里月租只要 12345 美元。"
    reply, feedback = review_studies(
        draft, trace("discussion"), [], [], False, True, profiles=[housing()]
    )
    assert feedback and reply.status == "partial" and "12345" not in reply.answer


def test_verified_district_not_composite_id_or_borough_digit() -> None:
    places = public_areas("NYU Tandon", [])
    table = Table(id="E1", query=Query(districts=[302]))
    summarize(table, [Row(count=302)])
    for label in ("第302报告区", "302区", "第三社区区", "第3区"):
        assert bind(f"布鲁克林{label}有[E1.total]件。", [table], places=places).text == (
            "布鲁克林第2社区区有302件。"
        )
    assert (
        bind("Brooklyn Community District 3", [table], places=places).text
        == "Brooklyn Community District 2"
    )
    assert bind("Queens Community District 3", [table], places=places).rejected
    assert bind("否定的例子：不是第3区。", [table], places=places).rejected
    grouped = Table(id="E2", query=Query(group_by=["district"]))
    summarize(grouped, [Row(labels=["302"], count=8), Row(labels=["109"], count=6)])
    assert bind("Brooklyn District 302 and Manhattan CD 109", [grouped]).text == (
        "Brooklyn Community District 2 and Manhattan Community District 9"
    )


def test_street_digits_are_not_unverified_measures() -> None:
    places = [
        PublicArea(
            name="West 86th Street & 3rd Avenue",
            borough="MANHATTAN",
            district=None,
            kind="intersection",
            note="synthetic",
            anchor=(-74, 40.7),
        )
    ]
    table = Table(id="E1", query=Query(boroughs=["MANHATTAN"]))
    summarize(table, [Row(count=10)])
    for label in ("West 86th Street", "W. 86 St", "West 86th Street & 3rd Avenue"):
        text = f"Near {label}, check the windows after dark."
        assert bind(text, [table], places=places).text == text
        assert study_text(text, [], [housing()], places=places)[0] == text
        assert bind(f"Near {label}, 86 requests.", [table], places=places).rejected
        with pytest.raises(InvalidAction):
            study_text(f"Near {label}, 86 requests.", [], [housing()], places=places)
    assert bind("Near West 77th Street, check the windows.", [table], places=places).rejected


def test_weather_method_in_details_not_answer() -> None:
    study = StudyResult(
        id="W1",
        query=Study(operation="summary", variable="TAVG"),
        stations=[],
        rows=[Facts(label="example", metrics={"daily_mean": 14.8957})],
        series=[
            Series(label="local", members=[Member(id="USW00094728")], method="mean", points=[])
        ],
    )
    draft = Decision(goals=["weather"], answer="均温约 [ W1 . 1 . daily_mean ]°C。")
    reply, feedback = review_studies(
        draft, trace("weather"), [study], [], False, True, question="那边天气呢？"
    )
    assert not feedback and reply.answer == "均温约 15°C。"
    assert "TAVG" in reply.details and reply.studies[0].rows[0].metrics["daily_mean"] == 14.8957
    other = study.model_copy(deep=True)
    other.id = "W2"
    other.rows[0].metrics["daily_mean"] = 14.95
    text = "[W1.1.daily_mean] / [W2.1.daily_mean]"
    assert study_text(text, [study, other], brief=True)[0] == "14.9 / 14.95"
    other.query.variable = "PRCP"
    assert study_text(text, [study, other], brief=True)[0] == "15 / 15"
