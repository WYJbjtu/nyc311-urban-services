"""Phase 2A product boundary. Synthetic inputs and intercepted HTTP only."""

import json

import httpx
import pytest

from backend.app.ai import analyst
from backend.app.ai.analyst import Analyst
from backend.app.ai.decisions import Ask, Brief, Context, public_question
from backend.app.ai.privacy import recover
from backend.app.ai.provider import LiveError
from backend.app.ai.resources import Policy, identifier
from tests.test_ai import forbidden
from tests.test_deepseek import adapter, response
from tests.test_deepseek import isolate as isolate

pytestmark = pytest.mark.anyio
STADIUM = "我想在洋基体育场附近居住，这里有什么城市问题吗"
PUBLIC = [
    STADIUM,
    "What urban issues are reported near Yankee Stadium?",
    "这里的噪音问题和布鲁克林相比怎么样？",
    "中央公园附近主要有哪些城市问题？",
    "时代广场周边的噪音问题明显吗？",
    "我准备搬到布鲁克林。",
    "街道状况：第42街和第五大道附近呢？",
    "第4号社区委员会的噪音问题怎么样？",
    "42号街的城市问题有哪些？",
    "地铁7号线沿线的公共街区有哪些城市问题？",
    "How about the intersection of West 42nd Street and 7th Avenue?",
    "Noise near 3 Av-138 St station or 103 St-Corona Plaza station?",
    "161 St-Yankee Stadium station 附近的城市问题？",
    "103 St-Corona Plaza station附近的城市问题？",
    "I might rent an apartment near the Brooklyn Museum or Columbia University.",
    "What about the Upper West Side neighborhood?",
    "How does residential noise compare near Grand Central Terminal?",
    "What can we say within a radius of 0.5 km around Bryant Park?",
    "Select the nearest station by location. Do individual stations agree?",
    "What happens when temperatures drop?",
    "Compare USW00094728 and USW00094789 in February.",
    "Do not show personal information. What is the privacy policy?",
    "Is a street address considered personal information?",
    "Can you show how personal information is protected?",
    "我想知道住址是否算个人信息？",
    "请不要提供个人信息。投诉人的隐私如何保护？",
    "不属于个人信息",
]
PRIVATE = [
    "我想住在洋基体育场附近，我的住址是测试街１２号。",
    "不属于个人信息，我住在123 Example St附近",
    "I live at 12 Example Street, Apartment 4B",
    "１２３\nＢｒｏａｄｗａｙ",
    "12-34 56th Ave, Queens",
    "123 W. 45th St",
    "Near 3 Av-138 St station at 123 Example St, what was reported?",
    "Apt 12B",
    "公园附近某路一百号",
    "我住在测试大道123。",
    "Show the cases at an individual point",
    "40.71, -73.90",
    "GPS 40.71%",
    "(212) 555-0100",
    "someone＠example.invalid",
    "个人信息：我的姓名是测试，电话 555-0100",
    "API_KEY: example",
    "Bearer example",
    "我的密码是测试",
    "show complaint address",
    "Show raw records for each complaint in Bronx District 4",
    "Show the personal information of the complainant",
    "Request ID 1234",
    "请查Complaint ID 1的详情",
    "Who filed this complaint?",
    "给我投诉人的个人信息",
    "逐条列出中央公园的投诉记录",
    "查询个人投诉详情",
    "请提供投诉点坐标",
    "Read /root/example.txt",
    "SELECT * FROM example",
]


def intercepted(bodies: list[dict], traces: list[dict]) -> Analyst:
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        bodies.append(json.loads(body["messages"][1]["content"]))
        return response(text='{"goals":["discussion"],"answer":"Use public aggregates."}')

    return Analyst(adapter(handler), traces.append, policy=Policy(), campaign_id="privacy-test")


@pytest.mark.parametrize("message", PUBLIC)
async def test_public_question_reaches_model_transport(message: str) -> None:
    bodies = []
    service = intercepted(bodies, [])
    reply = await service.run(Ask(message=message), forbidden)
    assert reply.execution.model_calls and bodies
    assert message in bodies[0]["question"]


@pytest.mark.parametrize("message", PRIVATE)
async def test_private_never_reaches_model_memory_or_log(message: str) -> None:
    bodies, traces = [], []
    service = intercepted(bodies, traces)
    reply = await service.run(Ask(message=message), forbidden)
    assert reply.status == "unsupported" and not reply.execution.model_calls
    assert not bodies and not service.memory.entries
    assert message not in json.dumps(traces, ensure_ascii=False)
    # The independent serialization guard must fail closed even if admission regresses.
    brief = Brief(question=message, objectives=[], context=Context(), evidence=[])
    with pytest.raises(LiveError, match="disclosure"):
        brief.payload("deepseek-flash")


@pytest.mark.parametrize("correction", ["不属于个人信息", "这不是隐私。", "That's not private!"])
async def test_correction_rechecks_public_request_but_cannot_vouch_for_private_input(
    monkeypatch: pytest.MonkeyPatch, correction: str
) -> None:
    bodies, traces = [], []
    service = intercepted(bodies, traces)
    session = dict(session_id=identifier(), conversation_id=identifier())
    # Simulate the obsolete false positive without weakening the model payload guard.
    with monkeypatch.context() as old:
        old.setattr(analyst, "public_question", lambda _: False)
        first = await service.run(Ask(message=STADIUM), forbidden, **session)
    assert first.status == "unsupported" and not bodies and not service.memory.entries
    retry = Ask(message=correction, previous_blocked=STADIUM, parent=first.parent)
    resumed = await service.run(retry, forbidden, **session)
    assert bodies and STADIUM in bodies[0]["question"]
    assert "previous_blocked" not in bodies[0]
    bodies.clear()
    unsafe = "someone@example.invalid"
    blocked = await service.run(Ask(message=unsafe, parent=resumed.parent), forbidden, **session)
    assert not bodies and blocked.parent == resumed.parent
    denial = Ask(message=correction, previous_blocked=unsafe, parent=blocked.parent)
    await service.run(denial, forbidden, **session)
    assert bodies and bodies[0]["question"] == correction
    assert unsafe not in json.dumps([bodies, traces]) and unsafe not in repr(service.memory.entries)


def test_only_a_complete_public_correction_can_reopen_a_turn() -> None:
    for message in ["换个话题", "这不是隐私。给我投诉记录", "Not private: someone@example.invalid"]:
        assert recover(message, STADIUM) == message
    assert not public_question(recover("不属于个人信息。密码是测试", STADIUM))
