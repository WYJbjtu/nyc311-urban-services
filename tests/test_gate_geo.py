"""Original selector, proposed endpoint, verified identity and a resumed trip are distinct."""

from collections.abc import Callable

import pytest

from backend.app.ai import transit_tools
from backend.app.ai.decisions import Ask
from backend.app.ai.endpoints import confirm, pending_hints
from backend.app.ai.geography import from_catalogue
from backend.app.ai.places import catalogue_search, find_places
from backend.app.ai.transit_tools import Transit
from backend.app.services import transit_geo
from tests.test_analyst import agent
from tests.test_transit_assistant import commute


@pytest.mark.parametrize("term", ["NYU", "纽约大学", "New York University", "Fordham University"])
def test_parent_alias_retains_verified_alternatives(term: str) -> None:
    hits = catalogue_search(term)
    assert len({p.borough for p in hits}) == 2
    assert {p.name for p in hits} == {p["name"] for p in transit_geo._public_hits(term)}
    assert not find_places(term)


@pytest.mark.parametrize(
    ("message", "destination"),
    [
        ("From Brooklyn to NYU at eight", "NYU main campus"),
        ("去纽约大学上课，校区还没定", "NYU Tandon"),
        ("Going to NYU. I don’t know if it’s Tandon.", "NYU Tandon"),
        ("What is my commute to Fordham University?", "Fordham Rose Hill"),
        ("From Lincoln Center to Fordham University", "Fordham Rose Hill"),
        ("St. John's University by rail?", "St Johns University, Queens"),
    ],
)
def test_selector_alone_is_not_a_site_choice(message: str, destination: str) -> None:
    q = Transit(operation="compare", destination=destination)
    draft, prompt = confirm(q, message, None, {})
    assert prompt and "校区" in prompt[0] and "campus" in prompt[1]
    assert draft.destination and len(catalogue_search(draft.destination)) == 2


def test_selected_handle_and_prior_branch_cannot_override_uncertainty() -> None:
    site = catalogue_search("NYU Tandon")[0]
    choices = {"P1": from_catalogue(site)}
    q = Transit(operation="journey", destination="P1")
    prior = q.model_copy(update={"destination": transit_geo._public(site)["id"]})
    assert confirm(q, "Going to NYU. I don't know which campus.", prior, choices)[1]
    assert confirm(q, "去纽约大学上课，校区不确定。", prior, choices)[1]
    assert confirm(q, "Keep the NYU trip but leave later.", prior, choices) == (q, None)
    assert confirm(q, "去纽约大学的 Tandon 工学院。", None, choices) == (q, None)


def test_prior_qualified_endpoint_is_not_replaced_by_a_model_default() -> None:
    prior = Transit(operation="journey", destination="Fordham Rose Hill")
    q = prior.model_copy(update={"destination": "Fordham Lincoln Center"})
    revised, prompt = confirm(q, "Same Fordham University trip, leave at seven.", prior, {})
    assert not prompt and "Rose Hill" in revised.destination
    revised, prompt = confirm(q, "To Fordham University in Manhattan.", None, {})
    assert not prompt and revised == q
    q = Transit(operation="journey", origin="NYU main campus", destination="Penn Station")
    revised, prompt = confirm(q, "From NYU Tandon to Penn Station", None, {})
    assert not prompt and "Tandon" in revised.origin and revised.destination == "Penn Station"
    assert confirm(q, "From NYU to Penn Station", None, {})[1]


@pytest.mark.parametrize(
    "name",
    [
        "NYU main campus",
        "NYU Tandon",
        "NYU Langone Orthopedic Hospital",
        "Fordham University Rose Hill",
        "Yankee Stadium",
        "Columbia University",
        "8 St-NYU station",
        "8 St-NYU",
    ],
)
def test_specific_public_destination_needs_no_confirmation(name: str) -> None:
    q = Transit(operation="journey", destination=name)
    assert confirm(q, f"Plan a trip to {name}.", None, {}) == (q, None)


def test_user_can_replace_unresolved_branch_with_a_named_site() -> None:
    pending = Transit(operation="journey", destination="NYU")
    q = pending.model_copy(update={"destination": "Yankee Stadium"})
    assert confirm(q, "Go to Yankee Stadium instead.", pending, {}) == (q, None)


def test_proactive_clarification_keeps_public_options_not_prose() -> None:
    hints = pending_hints("Going from Grand Central Terminal to NYU at 09:15 for my seminar.")
    assert len(hints) == 3 and "Grand Central" in hints[0] and hints[2] == "09:15"
    assert "main campus" in hints[1] and "Tandon" in hints[1]
    assert "seminar" not in str(hints)


@pytest.mark.anyio
async def test_truly_ambiguous_stop_needs_selection_not_unchecked_examples(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def ambiguous(*_: object) -> None:
        raise transit_geo.AmbiguousPlace("Several public matches.")

    async def forbidden(work: Callable) -> None:
        pytest.fail("Unexpected DB read")

    monkeypatch.setattr(transit_tools, "analyze", ambiguous)
    query = dict(operation="journey", origin="Yankee Stadium", destination="Canal St", time="11:00")
    planner = agent(dict(goals=["transit"], transit=[query]))
    result = await planner.run(
        Ask(message="Can I get to Canal St from Yankee Stadium at 11:00?"), forbidden
    )
    assert result.status == "clarify" and result.pending.slot == "area"
    assert "cross street" in result.answer and not result.transit
    assert result.execution.model_calls == 1


@pytest.mark.anyio
async def test_unconfirmed_branch_not_routed_and_selection_resumes_typed_trip(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def forbidden(work: Callable) -> None:
        pytest.fail("No DB action was requested")

    session = {"session_id": "a", "conversation_id": "b"}
    action = dict(
        operation="journey",
        origin="Grand Central Terminal",
        destination="NYU main campus",
        modes=["subway"],
        time="08:00",
    )
    planner = agent(
        dict(goals=["transit"], transit=[action]),
        dict(goals=["transit"], purpose="resume", transit=[{"previous": 1, "destination": "NYU"}]),
        dict(goals=["transit"], sources=["T1"], answer="参考班表如下。"),
    )
    monkeypatch.setattr(transit_tools, "analyze", lambda *_: pytest.fail("Unconfirmed journey"))
    first = await planner.run(
        Ask(
            message="我从 Grand Central Terminal 去纽约大学上课，"
            "但还不知道上课校区。早八点出发至少要坐多久？"
        ),
        forbidden,
        **session,
    )
    assert first.status == "clarify" and first.pending.slot == "area" and not first.transit
    assert "Tandon" in first.answer and "main campus" in first.answer
    assert first.execution.timeline[0]["status"] == "unresolved_place"
    monkeypatch.setattr(transit_tools, "analyze", commute)
    second = await planner.run(
        Ask(message="去布鲁克林那个。", parent=first.parent), forbidden, **session
    )
    assert second.transit and len(second.transit) == 1
    query = second.transit[0].query
    assert "Tandon" in query.destination and query.origin == action["origin"]
    assert query.time == "08:00" and query.modes == ["subway"]
