"""State machine and intent/execution checks with no DB or network access."""

import json

import pytest

from backend.app.ai.boundary import trusted_pending
from backend.app.ai.contracts import Answer, Context, Dates, Question, Scope
from backend.app.ai.fake import Deterministic, plan
from backend.app.ai.geography import extract, resolve_area
from backend.app.ai.intent import committed, interpret
from backend.app.ai.orchestrator import ToolCallingStrategy
from backend.app.ai.periods import period
from backend.app.ai.provider import Call, ProviderError, Turn, messages
from backend.app.schemas.geography import DISTRICTS
from evaluation.ai.phase1a3 import corpus
from tests.test_ai import MSG, OCT, Scripted, forbidden, synthetic
from tests.test_ai import ready as ready

pytestmark = pytest.mark.anyio


@pytest.mark.parametrize(
    "name",
    [
        "Bronx District 1",
        "Bronx第一区",
        "District 1 in the Bronx",
        "201",
        "the Bronx Community Board #1",
        "BX CD 01",
        "1st district of the Bronx",
        "布朗克斯第1区",
        "01 BRONX",
        "布朗克斯1区",
        "布朗克斯第一社区",
        "布朗士第一区",
        "Bronx district one",
        "布朗克斯社区区1",
        "ＢＸ ＣＤ ０１",
    ],
)
def test_canonical_variants(name: str) -> None:
    assert [a.identifier for a in resolve_area(name)] == ["201"]


def test_registry_and_ambiguity() -> None:
    for code, (borough, board) in DISTRICTS.items():
        for form in (str(code), board, f"{borough} Community District {code % 100}"):
            assert [a.identifier for a in resolve_area(form)] == [str(code)]
    assert not extract("How many 311 complaints?").numbers
    assert len(resolve_area("District 1")) == 5
    assert resolve_area("1") == resolve_area("District 1")
    assert (
        interpret(Question(message="Count in Bronx 1 for May 2025")).draft.places[0].district == 201
    )
    assert (
        interpret(Question(message="Count in Downtown Brooklyn in October 2025")).refusal
        == "clarify"
    )
    assert (
        interpret(Question(message="10 most common categories in October 2025")).draft.limit == 10
    )
    for invalid in (
        "Bronx District 301",
        "Queens CD 15",
        "Bronx District 1 in Brooklyn",
        "SoHo, Manhattan",
    ):
        assert not resolve_area(invalid)


@pytest.mark.parametrize(
    "text,start,end",
    [
        ("October 8–14, 2025", "2025-10-08", "2025-10-14"),
        ("from Oct. 1 through Oct. 6, 2025", "2025-10-01", "2025-10-06"),
        ("九月", "2025-09-01", "2025-09-30"),
        ("2025年9月28日至10月4日", "2025-09-28", "2025-10-04"),
        ("between March 6 and March 19, 2025", "2025-03-06", "2025-03-19"),
        ("previous month", "2025-09-01", "2025-09-30"),
        ("下个月", "2025-11-01", "2025-11-30"),
        ("next day", "2025-11-01", "2025-11-01"),
        ("same period", "2025-10-01", "2025-10-31"),
        ("2024-02", "2024-02-01", "2024-02-29"),
        ("from 6 August to 20 August 2025", "2025-08-06", "2025-08-20"),
        ("2025年10月2日到8日", "2025-10-02", "2025-10-08"),
    ],
)
def test_bounds(text: str, start: str, end: str) -> None:
    assert period(text, Dates(**OCT)).dates == Dates(start=start, end_inclusive=end)


def test_no_unanchored_or_disjoint_guess() -> None:
    assert period("How many?", None).source == "missing"
    for text in (
        "last month",
        "next week",
        "上个月",
        "February",
        "2025-02-29",
        "June 1 and 3, 2025",
        "first week of May 2025",
        "2025-10-03 through 10-09",
        "since March 2025",
        "2025年10月上旬",
        "January 2024 to April 2025",
    ):
        assert period(text, None).dates is None
    assert (
        period("previous month", Dates(start="2025-01-01", end_inclusive="2025-01-31")).dates.start
        == "2024-12-01"
    )


def question(text: str, prev: Answer | None = None) -> Question:
    return Question(
        message=text,
        history=prev.history if prev else [],
        pending=prev.pending if prev else None,
        attempted=prev.attempted if prev else None,
    )


async def ask(text: str, prev: Answer | None = None) -> Answer:
    return await ToolCallingStrategy(Deterministic()).run(question(text, prev), synthetic)


def test_calendar_and_borough_modifiers_do_not_become_place_names() -> None:
    parent = Context(
        scope=Scope(**OCT, borough="QUEENS", district=403), tool_name="get_area_summary"
    )
    earlier = interpret(
        Question(message="Give me a total for the prior calendar month.", history=[parent])
    )
    assert not earlier.refusal and earlier.draft.places[0].district == 403
    assert earlier.draft.dates == Dates(start="2025-09-01", end_inclusive="2025-09-30")
    for word in ("whole", "entire"):
        text = f"Total for the {word} borough."
        wider = interpret(Question(message=text, history=[parent]))
        assert not wider.refusal and wider.draft.places[0].borough == "QUEENS"
        assert wider.draft.places[0].district is None
        assert interpret(Question(message=text)).pending.needs == "area"
    assert interpret(Question(message="Total for the prior month?")).pending.needs == "dates"
    for text in ("Total for the prior month in Soho?", "Count for the entire borough and Yonkers?"):
        assert interpret(Question(message=text, history=[parent])).pending.needs == "area"


@pytest.mark.usefixtures("ready")
async def test_clarification_is_signed_and_not_a_success() -> None:
    initial = await ask("Count requests in District 1 in October 2025")
    assert not initial.history and initial.pending.board == 1
    reply = question("The Bronx", initial)
    assert trusted_pending(reply)
    wire = json.loads(messages(reply, [])[1]["content"])
    assert "proof" not in wire["pending"] and "options" not in wire["pending"]
    forged = reply.model_copy(deep=True)
    forged.pending.board = 2
    blocked = await ToolCallingStrategy(Scripted()).run(forged, forbidden)
    assert blocked.status == "unsupported" and not blocked.pending
    fixed = await ask("The Bronx", initial)
    assert (
        fixed.status == "success" and not fixed.pending and fixed.history[-1].scope.district == 201
    )
    assert committed(fixed.history).places[0].level == "district"
    missing = await ask("Count requests in Queens District 3")
    assert missing.pending.needs == "dates" and not missing.history
    completed = await ask("October 2025", missing)
    assert completed.history[-1].scope.district == 403
    assert not interpret(question("October 2025")).previous.places


@pytest.mark.usefixtures("ready")
async def test_category_replacement_removal_and_failed_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "backend.app.ai.registry.dictionary",
        lambda _: ["Noise", "Noise - Park", "Graffiti", "Illegal Parking"],
    )
    prior = await ask(MSG)
    ambiguous = await ask("How many noise complaints in the Bronx in October 2025?", prior)
    assert ambiguous.status == "ambiguous_problem" and ambiguous.history == prior.history
    resolved = await ask("Noise - Park", ambiguous)
    assert resolved.history[-1].scope.category_label == "Noise - Park"
    assert resolved.history[-1].scope.borough == "BRONX"
    switched = await ask("Now Queens", resolved)
    assert switched.history[-1].scope.category_label == "Noise - Park"
    changed = await ask("Graffiti instead", switched)
    assert changed.history[-1].scope.category_label == "Graffiti"
    cleared = await ask("Remove the category filter", changed)
    assert cleared.history[-1].scope.category_label is None
    assert cleared.history[-1].scope.borough == "QUEENS"
    incomplete = await ask("Count illegal parking complaints in Manhattan")
    corrected = await ask("October 2025", incomplete)
    assert corrected.history[-1].scope.category_label == "Illegal Parking"


@pytest.mark.usefixtures("ready")
async def test_success_failure_and_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    first = await ask("Summary for Bronx district 2 from 2025-10-03 through 2025-10-07")
    bad = await ask("What is the average rent?", first)
    assert bad.status == "unsupported" and bad.history == first.history and not bad.pending
    failed = await ToolCallingStrategy(Scripted(ProviderError())).run(
        question("What about Brooklyn?", bad), forbidden
    )
    assert failed.history == first.history
    metric = await ask("What was the median closure time?", failed)
    assert failed.attempted.intent.places[0].borough == "BROOKLYN"
    assert metric.history[-1].scope.borough == "BROOKLYN"
    assert metric.history[-1].scope.start == first.history[-1].scope.start
    assert first.history[-1].scope.district == 202
    assert metric.history[-1].tool_name == "get_closure_statistics"
    wider = await ask("Remove the district filter", first)
    assert wider.history[-1].scope.borough == "BRONX" and wider.history[-1].scope.district is None
    local = await ask("District 4 instead", first)
    assert local.history[-1].scope.district == 204
    new = await ask("What about Queens?", local)
    assert new.history[-1].scope.district is None and new.history[-1].scope.borough == "QUEENS"
    assert (
        new.history[-1].scope.start == "2025-10-03"
        and new.history[-1].scope.end_inclusive == "2025-10-07"
    )
    conflict = await ask("District 201", new)
    assert conflict.status == "clarify" and conflict.history == new.history
    monkeypatch.setattr(
        "backend.app.ai.registry.coverage.availability", lambda *args: "unavailable"
    )
    unavailable = await ask("What about November?", new)
    assert unavailable.status == "unavailable" and unavailable.history == new.history


@pytest.mark.usefixtures("ready")
async def test_rank_and_compare_changes() -> None:
    too_many = await ask("Rank the top 41 agencies for Queens in October 2025")
    assert (
        too_many.status == "invalid_parameters" and "20" in too_many.answer and not too_many.history
    )
    repaired = await ask("2", too_many)
    assert repaired.history[-1].limit == 2 and repaired.history[-1].dimension == "agencies"
    pair = await ask("Compare Queens and Manhattan in October 2025")
    assert len(committed(pair.history).places) == 2
    again = await ask("From 2025-10-02 through 2025-10-09", pair)
    assert [e.scope.borough for e in again.evidence] == ["QUEENS", "MANHATTAN"]
    assert len({e.batch for e in again.evidence}) == 1
    assert all(e.scope.end_inclusive == "2025-10-09" for e in again.evidence)
    narrowed = await ask("Just Manhattan", again)
    assert len(committed(narrowed.history).places) == 1


@pytest.mark.parametrize(
    "text,name,args",
    [
        (MSG, "get_area_summary", dict(**OCT, borough="QUEENS")),
        ("Count requests in Atlantis in October 2025", "get_area_summary", OCT),
        (
            "Count requests in Downtown, Manhattan in October 2025",
            "get_area_summary",
            dict(**OCT, borough="MANHATTAN"),
        ),
        (
            "How many streetlight complaints in Brooklyn in October 2025?",
            "get_area_summary",
            dict(**OCT, borough="BROOKLYN"),
        ),
        (
            "Count requests in Queens, Manhattan and Brooklyn in October 2025",
            "get_area_summary",
            OCT,
        ),
        ("Count requests there in October 2025", "get_area_summary", OCT),
        ("How many heat and noise complaints in October 2025?", "get_area_summary", OCT),
        (MSG, "get_closure_statistics", dict(**OCT, borough="BROOKLYN")),
        (MSG, "get_area_summary", dict(**OCT, borough="BROOKLYN", district=301)),
        (MSG, "get_area_summary", dict(**OCT, borough="BROOKLYN", category_label="Graffiti")),
        (
            "Brooklyn in October 2025, top 10 agencies",
            "get_grouped_statistics",
            dict(**OCT, borough="BROOKLYN", limit=3, dimension="agencies"),
        ),
        (
            "Show daily requests in Brooklyn in October 2025",
            "get_request_trend",
            dict(**OCT, borough="BROOKLYN", granularity="monthly"),
        ),
        (
            "Count Brooklyn requests from 2025-10-03 through 2025-10-07",
            "get_area_summary",
            dict(**OCT, borough="BROOKLYN"),
        ),
        (
            "Compare Brooklyn and Queens in October 2025",
            "get_area_summary",
            dict(**OCT, borough="BROOKLYN"),
        ),
        (
            "How many noise complaints in Brooklyn in October 2025?",
            "get_area_summary",
            dict(**OCT, borough="BROOKLYN", category_label="Noise - Park"),
        ),
        ("Summary for the previous month", "get_area_summary", OCT),
    ],
)
async def test_wrong_proposal_never_reaches_checkout(text: str, name: str, args: dict) -> None:
    provider = Scripted(Turn(calls=[Call(id="prop", name=name, arguments=args)]))
    result = await ToolCallingStrategy(provider).run(question(text), forbidden)
    assert (
        result.status in {"invalid_parameters", "clarify"}
        and not result.history
        and not result.references
    )


@pytest.mark.usefixtures("ready")
async def test_sparse_model_patch_does_not_mutate_wire_call() -> None:
    prior = await ask("Give a summary for Manhattan District 2 on 2025-10-02")
    call = Call(
        id="b",
        name="get_area_summary",
        arguments={"start": "2025-10-03", "end_inclusive": "2025-10-03"},
    )
    provider = Scripted(Turn(calls=[call]), Turn(final="ANSWER"))
    result = await ToolCallingStrategy(provider).run(question("Next day", prior), synthetic)
    assert result.status == "success" and result.evidence[0].scope.district == 102
    assert "borough" not in call.arguments
    assert result.execution.filled_fields == ["borough", "district"]
    assert result.execution.date_source == "relative"


@pytest.mark.parametrize(
    "text", ["Top -2", "Top 0", "Top 200", "Top twenty-five", "Top 3.5", "前五十"]
)
async def test_out_of_bounds_rank_cannot_be_replaced(text: str) -> None:
    result = await ToolCallingStrategy(Deterministic()).run(
        question(f"{text} agencies in October 2025"), forbidden
    )
    assert result.status == "invalid_parameters" and result.pending.needs == "limit"


@pytest.mark.usefixtures("ready")
async def test_district_comparison_is_atomic_and_signed() -> None:
    pair = await ask("Compare Manhattan District 2 with Queens District 6 in October 2025")
    assert [e.scope.district for e in pair.evidence] == [102, 406]
    assert len({e.batch for e in pair.evidence}) == 1
    for history in (pair.history[:1], pair.history[::-1]):
        q = Question(message="Next month", history=history)
        blocked = await ToolCallingStrategy(Scripted()).run(q, forbidden)
        assert blocked.status == "unsupported" and not blocked.history
    for mismatch in (dict(start="2025-10-02"), dict(category_label="Graffiti"), dict(district=405)):
        calls = [
            Call(id="a", name="get_area_summary", arguments=pair.history[0].scope.model_dump()),
            Call(
                id="b",
                name="get_area_summary",
                arguments={**pair.history[1].scope.model_dump(), **mismatch},
            ),
        ]
        blocked = await ToolCallingStrategy(Scripted(Turn(calls=calls))).run(
            question("Same period", pair), forbidden
        )
        assert blocked.status == "clarify" and blocked.history == pair.history


@pytest.mark.usefixtures("ready")
async def test_repeated_clarification_does_not_commit_or_erase_scope() -> None:
    ambiguous = await ask("Count requests for District 2 in October 2025")
    again = await ask("Which one?", ambiguous)
    assert not again.history and again.pending.board == 2
    prior = await ask("Brooklyn", again)
    assert prior.history[-1].scope.district == 302
    assert (await ask("Tell me a joke", prior)).status == "unsupported"
    invalid = await ask("Top 48 agencies in Queens in October 2025", prior)
    assert invalid.history == prior.history and invalid.pending.draft.places[0].borough == "QUEENS"
    resumed = await ask("Show the median closure time instead", invalid)
    assert resumed.history[-1].scope == prior.history[-1].scope and not resumed.pending
    assert resumed.history[-1].tool_name == "get_closure_statistics"


@pytest.mark.usefixtures("ready")
async def test_synthesis_failure_commits_only_a_complete_rendered_result() -> None:
    initial = await ask(MSG)
    provider = Scripted(
        Turn(calls=[Call(id="r", name="get_area_summary", arguments=dict(**OCT, borough="BRONX"))]),
        ProviderError(),
    )
    failed = await ToolCallingStrategy(provider).run(
        question("Switch to Bronx", initial), synthetic
    )
    assert failed.status == "success" and failed.execution.outcome == "degraded_success"
    assert failed.references and failed.history[-1].scope.borough == "BRONX"
    assert not failed.pending and not failed.attempted
    subsequent = await ask("Show weekly counts", failed)
    assert subsequent.history[-1].scope == failed.history[-1].scope
    assert subsequent.history[-1].granularity == "weekly"


def test_all_historical_failure_inputs_have_regression_coverage() -> None:
    # No fresh examples. Replay the inputs with their parents' intended filters,
    # asserting scope decisions here; the separate DB regression checks full outcomes.
    failures = {
        "metric",
        "bronx",
        "leading",
        "parking",
        "custom",
        "closure",
        "noise",
        "missing",
        "invalid",
        "hu01",
        "hu02",
        "hu03",
        "hu08",
        "hu11",
    }
    seen = set()
    for group in ("original", "holdout"):
        cases, specs = corpus(group)
        threads = {}
        for item in cases:
            key = item["id"]
            spec = specs[key]
            thread = item.get("thread")
            q = Question(message=item["question"], history=threads.get(thread, []))
            if key in failures:
                seen.add(key)
                intent = interpret(q)
                draft = intent.draft
                if "dates" in spec:
                    assert [draft.dates.start, draft.dates.end_inclusive] == spec["dates"]
                    assert draft.places[0].district == spec.get("district")
                    assert draft.places[0].borough == spec.get("borough")
                if key == "invalid":
                    assert intent.refusal == "invalid_parameters"
                elif key == "missing":
                    assert intent.pending.needs == "dates"
                else:
                    assert plan(q, []).calls[0].name == (
                        "resolve_problem" if key == "parking" else spec["tool"]
                    )
            if thread and "dates" in spec:
                threads[thread] = [
                    Context(
                        tool_name=spec["tool"],
                        scope=Scope(
                            start=spec["dates"][0],
                            end_inclusive=spec["dates"][1],
                            borough=spec.get("borough"),
                            district=spec.get("district"),
                        ),
                        dimension=spec.get("dimension"),
                        limit=spec.get("limit"),
                    )
                ]
    assert seen == failures
