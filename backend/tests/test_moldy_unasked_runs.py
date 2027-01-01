"""A run that starts without a new question is told of the main chat's tools and uses none.

An instruction left over when a run ended starts one, and so does a goal that is not reached.
"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select

from app.agent_runtime import runtime_component_builder
from app.agent_runtime.moldy_refused_calls import (
    GOAL_TURN_OFFLINE,
    NO_DRAFT,
    NO_PROPOSAL,
    NO_SCRIPT,
    NOT_ASKED,
    UNAVAILABLE,
)
from app.chat_recovery import fence
from app.config import settings
from app.feature_settings import CHAT_EXECUTION_CONTRACT
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.model import Model
from app.services import returned_turns
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from tests.anthropic_wire import text, tool_use
from tests.authz.g03_support import ag_ui_run_input
from tests.claude_requests import rewritten
from tests.conftest import TestSession
from tests.feature_setting_helpers import set_company_default
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_steer_branch import _rollover
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_links import install_memo
from tests.test_moldy_main_skills import attach_documents, make_document, ordinary
from tests.test_moldy_sent_requests import (
    CHILD_CALL,
    DRAFT_CALL,
    PROPOSAL_CALL,
    QUESTION,
    SAID,
    Blocks,
    Talk,
    protect,
    shared,
    told,
)
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_request_prefix_chats import _goal_given_up

SEARCH = tool_use("web_search", {"query": "환율"}, "toolu_02Se")
CALLS = {
    "moldy_platform_read": (tool_use("moldy_platform_read", {"kind": "usage"}), NOT_ASKED),
    "web_search": (SEARCH, NOT_ASKED),
    "web_scraper": (tool_use("web_scraper", {"url": "https://example.com"}), NOT_ASKED),
    "moldy_visualize": (
        tool_use("moldy_visualize", {"type": "chart", "title": "매출", "data": {}}),
        NOT_ASKED,
    ),
    "moldy_propose_work": (PROPOSAL_CALL, NO_PROPOSAL),
    "moldy_save_private_draft": (DRAFT_CALL, NO_DRAFT),
}

type Unasked = Callable[..., Awaitable[list[dict[str, Any]]]]


async def left_over(
    talk: Talk, *answers: Blocks, written_to: ConversationRun | None = None
) -> list[dict[str, Any]]:
    """What the run of an instruction sends that was written too late for the last run."""
    sent = len(talk.wire.requests)
    talk.wire.answers += answers or (SAID,)
    before = await talk.last()
    async with TestSession() as own:
        written = select(ConversationRunSteer.id).where(
            ConversationRunSteer.conversation_id == talk.chat
        )
        number = len((await own.scalars(written)).all()) + 1
        await _rollover(own, written_to or before, number)
    await dispatch_next_for_conversation(talk.chat)
    run = await talk.settled()
    assert run.id != before.id and run.execution_contract_version is None
    assert run.status in ("completed", "interrupted"), run.error_code
    return talk.wire.requests[sent:]


async def goal(talk: Talk, *answers: Blocks) -> list[dict[str, Any]]:
    """What a question with a goal and the runs after it send until the goal is given up."""
    criteria = [{"kind": "nonempty_file", "logical_path": "report.md"}]
    body = {"expected_revision": 0, "title": "보고서 완성", "criteria": criteria}
    put = await talk.client.put(f"/api/conversations/{talk.chat}/goal", json=body)
    assert put.status_code == 200, put.text
    sent = len(talk.wire.requests)
    talk.wire.answers = (*talk.wire.answers[:sent], *answers, *[SAID] * 20)
    asked = [{"id": str(uuid4()), "role": "user", "content": "보고서를 써 주세요"}]
    props = {"moldy": {"main": await talk.main()}}
    body = ag_ui_run_input(talk.chat, messages=asked, forwardedProps=props)
    posted = await talk.client.post(f"/api/conversations/{talk.chat}/ag-ui/runs", json=body)
    assert posted.status_code == 200, posted.text
    await _goal_given_up()
    run = await talk.settled()
    assert run.status == "completed", run.error_code
    talk.wire.answers = talk.wire.answers[: len(talk.wire.requests)]
    return talk.wire.requests[sent:]


async def goal_goes_on(talk: Talk, *answers: Blocks) -> list[dict[str, Any]]:
    sent = await goal(talk, SAID, *answers)
    assert (await talk.last()).execution_contract_version is None
    return sent


@pytest.fixture(autouse=True)
def goals(monkeypatch: pytest.MonkeyPatch) -> None:
    set_company_default(monkeypatch, "chat.goals", True)


@pytest.fixture(params=[left_over, goal_goes_on])
def unasked(request: pytest.FixtureRequest) -> Unasked:
    return request.param


def result_of(requests: list[dict[str, Any]], call: dict[str, Any]) -> str:
    """What the model is told of ``call`` in the request after it."""
    found = [
        body
        for body in requests
        for block in body["messages"][-1]["content"]
        if isinstance(block, dict) and block.get("tool_use_id") == call["id"]
    ]
    assert len(found) == 1
    return told(found[0])


async def test_the_chat_starts_the_same(talk: Talk, unasked: Unasked) -> None:
    (first,) = await talk.post("안녕하세요")
    assert await unasked(talk)
    await talk.post("고마워요")

    assert set(CALLS) <= {tool["name"] for tool in first["tools"]}
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}
    assert not rewritten(talk.wire.requests)


@pytest.mark.parametrize("name", CALLS)
async def test_the_tools_of_the_main_chat_are_not_used(
    talk: Talk, unasked: Unasked, name: str
) -> None:
    """The person is not asked, and nothing is read or saved."""
    call, reason = CALLS[name]
    await talk.post("안녕하세요")
    sent = await unasked(talk, [call], SAID)

    assert reason in result_of(sent, call)
    async with TestSession() as own:
        runs = await own.scalars(select(ConversationRun.status).distinct())
        assert runs.all() == ["completed"]


async def ask(talk: Talk, *answers: Blocks) -> list[dict[str, Any]]:
    return await talk.post("보고서를 써 주세요", *answers)


@pytest.mark.parametrize("sends", [ask, left_over, goal_goes_on])
@pytest.mark.parametrize("name", CALLS)
async def test_no_one_is_told_to_ask_again_where_that_would_not_help(
    talk: Talk, sends: Unasked, name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "execution_contract_mode", "off")
    call, _ = CALLS[name]
    await talk.post("안녕하세요")
    sent = await sends(talk, [call], SAID)

    assert (await talk.last()).execution_contract_version is None
    assert UNAVAILABLE in result_of(sent, call)


async def test_a_company_that_turned_contracts_off(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    set_company_default(monkeypatch, CHAT_EXECUTION_CONTRACT, False)
    assert UNAVAILABLE in result_of(await ask(talk, [SEARCH], SAID), SEARCH)


async def test_a_run_after_an_answer_is_told_the_same(talk: Talk) -> None:
    """A left-over instruction may ask the person. What the answer starts is no new question."""
    (first,) = await talk.post("안녕하세요")
    await left_over(talk, [QUESTION])
    assert (await talk.last()).status == "interrupted"
    sent = await talk.reply({"type": "respond", "message": "4분기"}, answers=([SEARCH], SAID))

    assert NOT_ASKED in result_of(sent, SEARCH)
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}


async def test_a_helper_does_not_use_them_either(talk: Talk) -> None:
    await talk.post("안녕하세요")
    sent = await left_over(talk, [CHILD_CALL], [SEARCH], SAID, SAID)

    assert NOT_ASKED in result_of(sent, SEARCH)


async def test_other_tools_of_a_goal(talk: Talk) -> None:
    """The reason does not name the web tools, which this chat only tells of."""
    today = tool_use("current_datetime", {}, "toolu_02To")
    await talk.post("안녕하세요")
    sent = await goal_goes_on(talk, [QUESTION], [today], SAID)

    assert GOAL_TURN_OFFLINE in result_of(sent, QUESTION)
    assert '"reference_date"' in result_of(sent, today)


async def test_a_long_chat_starts_the_same(
    talk: Talk, unasked: Unasked, db: Any, configured: Any
) -> None:
    (await db.get_one(Model, configured)).context_window = 200_000
    await db.commit()
    for number in range(9):
        await talk.post(f"{number}번째 질문", [text("답변 " * (8000 if number < 5 else 1))])
    (before,) = await talk.post("이어서 정리해 주세요")
    sent = [*await unasked(talk), *await talk.post("고마워요")]

    assert "주제 발췌입니다" in str(before["messages"][0])
    assert not rewritten([before, *sent])


async def test_a_withdrawn_result_stays_out(
    talk: Talk, unasked: Unasked, monkeypatch: pytest.MonkeyPatch
) -> None:
    await talk.post("3분기 매출을 조사해 주세요")
    (delivered,) = await talk.result()
    monkeypatch.setattr(returned_turns, "readable_job_conversations", AsyncMock(return_value={}))
    (before,) = await talk.post("이어서 정리해 주세요")
    sent = [*await unasked(talk), *await talk.post("고마워요")]

    assert "481" in str(delivered["messages"])
    assert not [body for body in (before, *sent) if "481" in str(body["messages"])]
    assert not rewritten([before, *sent])


@pytest.mark.parametrize("sends", [Talk.post, left_over, goal_goes_on])
async def test_a_withdrawn_result_is_left_out_when_saving_is_slow(
    talk: Talk, sends: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """What the chat shows is read from what is saved, the message under way included."""
    await talk.post("3분기 매출을 조사해 주세요")
    await talk.result()
    monkeypatch.setattr(returned_turns, "readable_job_conversations", AsyncMock(return_value={}))
    save, read, reading = InMemorySaver.aput, fence.visible_main_messages, asyncio.Event()

    async def slowly(*args: Any) -> Any:
        """Nobody reads the chat before it is saved."""
        reading.clear()
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(reading.wait(), 0.05)
        return await save(*args)

    async def seen(view: fence.RunFence) -> Any:
        reading.set()
        return await read(view)

    monkeypatch.setattr(InMemorySaver, "aput", slowly)
    monkeypatch.setattr(fence, "visible_main_messages", seen)
    today = tool_use("current_datetime", {}, "toolu_02To")
    asked = ["이어서 정리해 주세요"] if sends is Talk.post else []
    sent = await sends(talk, *asked, [today], SAID)

    assert '"reference_date"' in result_of(sent, today)
    assert not [body for body in sent if "481" in str(body["messages"])]


async def test_an_instruction_left_over_after_a_result(talk: Talk) -> None:
    (first,) = await talk.post("3분기 매출을 조사해 주세요")
    await talk.result()
    await left_over(talk)
    await talk.post("고마워요")

    assert {shared(body) for body in talk.wire.requests} == {shared(first)}
    assert not rewritten(talk.wire.requests)


async def test_a_skill_picked_for_a_question_is_not_read_again(
    talk: Talk, unasked: Unasked, db: Any, monkeypatch: Any, tmp_path: Any
) -> None:
    """That takes a question of the person's own. The run goes on without it."""
    skill, item = await install_memo(db, talk.client, monkeypatch, tmp_path)
    refs = {
        "version": 1,
        "bindings": [{"kind": "skill", "id": skill, "revision": item["revision"], "key": "x"}],
        "segments": [{"ref": "x", "display": "/memo"}, {"text": " 회의를 정리해 주세요"}],
    }
    (before,) = await talk.post("/memo 회의를 정리해 주세요", moldy={"composerRefs": refs})
    *_, during = await unasked(talk)
    (after,) = await talk.post("고마워요")

    with_skill = ["메모를 정리하세요." in str(body["messages"]) for body in (before, during, after)]
    assert with_skill == [True, False, True]


@ordinary
@pytest.mark.parametrize("found", [None, "redact", "block"])
async def test_a_question_with_a_goal_does_not_run_a_script(
    talk: Talk, db: Any, monkeypatch: Any, tmp_path: Any, found: str | None
) -> None:
    await attach_documents(talk, db, monkeypatch, tmp_path)
    if found:
        await protect(db, found)
    (first,) = await talk.post("안녕하세요")
    call = make_document(talk)
    sent = await goal(talk, [call], SAID)

    assert NO_SCRIPT in result_of(sent, call)
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}


@ordinary
async def test_a_script_is_not_run(
    talk: Talk, unasked: Unasked, db: Any, monkeypatch: Any, tmp_path: Any
) -> None:
    await attach_documents(talk, db, monkeypatch, tmp_path)
    (first,) = await talk.post("안녕하세요")
    call = make_document(talk)
    keys = AsyncMock()
    monkeypatch.setattr(runtime_component_builder, "resolve_runtime_credentials", keys)
    sent = await unasked(talk, [call], SAID)
    await talk.post("고마워요")

    assert "execute_in_skill" in {tool["name"] for tool in first["tools"]}
    assert NO_SCRIPT in result_of(sent, call)
    keys.assert_not_awaited()
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}
    assert not rewritten(talk.wire.requests)
