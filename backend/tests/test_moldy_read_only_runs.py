"""A read-only main chat stays read-only in the runs that start without a new question."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, update

from app.agent_runtime.moldy_access import READ_ONLY
from app.agent_runtime.moldy_refused_calls import NOT_ASKED
from app.config import settings
from app.conversation_runs.inbox import AgentInput, admit_inbox_post
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.memory import MemoryRecord
from app.services import moldy_access_state
from app.services.conversation_run_queue_persistence import InputSender
from app.services.conversation_run_queue_worker import dispatch_next_for_conversation
from tests.anthropic_wire import tool_use
from tests.claude_requests import rewritten
from tests.conftest import TestSession
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_reference import _conversation
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_access import apply, command, fresh
from tests.test_moldy_main_skills import attach_documents, make_document, ordinary
from tests.test_moldy_sent_requests import (
    CHILD_CALL,
    CTX,
    QUESTION,
    SAID,
    Blocks,
    Claude,
    Talk,
    shared,
)
from tests.test_moldy_sent_requests import talk as talk
from tests.test_moldy_sessions import configured as configured
from tests.test_moldy_unasked_runs import (
    Unasked,
    goal,
    goal_goes_on,
    left_over,
    result_of,
)
from tests.test_moldy_unasked_runs import goals as goals
from tests.test_moldy_unasked_runs import unasked as unasked

READS = {
    "calculator",
    "current_datetime",
    "moldy_platform_read",
    "moldy_visualize",
    "resolve_relative_date",
}
CALLS = {
    "write_file": {"file_path": "/conversations/{chat}/report.md", "content": "# 매출"},
    "save_user_memory": {"content": "분기 매출을 자주 묻습니다.", "reason": "선호"},
    "web_search": {"query": "환율"},
    "task": {"description": "매출 조사", "subagent_type": "general-purpose"},
}
type Sends = Callable[..., Awaitable[list[dict[str, Any]]]]


def called(talk: Talk, name: str) -> dict[str, Any]:
    args = {key: value.format(chat=talk.chat) for key, value in CALLS[name].items()}
    return tool_use(name, args, "toolu_02Ro")


async def switch(talk: Talk, mode: str = "read_only") -> None:
    await apply(talk.client, command(await fresh(talk.client), mode))


async def ask_before(*tools: str) -> None:
    interrupts = {"interrupt_on": dict.fromkeys(tools, True)}
    async with TestSession() as own:
        asks = [{"type": "human_in_the_loop", "params": interrupts}]
        await own.execute(update(Agent).values(middleware_configs=asks))
        await own.commit()


async def question(talk: Talk, *answers: Blocks) -> list[dict[str, Any]]:
    return await talk.post("보고서를 써 주세요", *answers)


async def message(talk: Talk, *answers: Blocks) -> list[dict[str, Any]]:
    """What the run of a message from another chat of the person sends."""
    sent = len(talk.wire.requests)
    talk.wire.answers += answers or (SAID,)
    async with TestSession() as own:
        agent = await own.get_one(Agent, UUID(talk.address["agent_id"]))
        other = await _conversation(own, agent, "지난 회의", source="ui")
        writer = ConversationRun(
            conversation_id=other.id,
            agent_id=agent.id,
            user_id=CTX.user_id,
            org_id=CTX.org_id,
            tenant_id=CTX.tenant_id,
            source="chat",
            status="completed",
            is_active=False,
        )
        own.add(writer)
        await own.flush()
        post = AgentInput(
            conversation_id=talk.chat,
            context=CTX,
            source="conversation_message",
            text="보고서를 써 주세요",
            delivery_key=str(uuid4()),
            sender=InputSender(other.id, writer.id, None),
            details={"from-title": "지난 회의"},
        )
        assert (await admit_inbox_post(own, post)).created
        await own.commit()
    await dispatch_next_for_conversation(talk.chat)
    run = await talk.settled()
    assert run.execution_contract_version is None and run.status == "completed", run.error_code
    return talk.wire.requests[sent:]


def tools_of(body: dict[str, Any]) -> set[str]:
    return {tool["name"] for tool in body["tools"]}


@pytest.fixture
def meanwhile(monkeypatch: pytest.MonkeyPatch) -> dict[int, Callable[[], Awaitable[None]]]:
    """What happens while the request of that number is answered."""
    steps: dict[int, Callable[[], Awaitable[None]]] = {}
    answer = Claude.__call__

    async def call(wire: Claude, request: Any) -> Any:
        step = steps.get(len(wire.requests))
        answered = answer(wire, request)
        if step:
            await step()
        return answered

    monkeypatch.setattr(Claude, "__call__", call)
    return steps


@pytest.mark.parametrize("sends", [left_over, goal, goal_goes_on, message])
async def test_the_chat_starts_the_same(talk: Talk, sends: Sends) -> None:
    await switch(talk)
    (first,) = await talk.post("안녕하세요")
    assert await sends(talk, SAID, SAID)
    await talk.post("고마워요")

    assert tools_of(first) == READS
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}
    assert not rewritten(talk.wire.requests)


@pytest.mark.parametrize("name", CALLS)
@pytest.mark.parametrize("sends", [question, left_over, goal, goal_goes_on, message])
async def test_only_reviewed_reads_run(talk: Talk, sends: Sends, name: str) -> None:
    """The person is not asked for the others, and nothing is written, sent or given away."""
    await ask_before(*CALLS)
    await switch(talk)
    await talk.post("안녕하세요")
    call = called(talk, name)
    sent = await sends(talk, [call], SAID)

    assert READ_ONLY in result_of(sent, call)
    async with TestSession() as own:
        assert set(await own.scalars(select(ConversationRun.status))) == {"completed"}
        assert not await own.scalar(select(MemoryRecord.id))


async def test_a_read_that_only_a_question_may_make(talk: Talk, unasked: Unasked) -> None:
    await switch(talk)
    await talk.post("안녕하세요")
    call = tool_use("moldy_platform_read", {"kind": "agent", "query": "보고서"}, "toolu_02Ro")

    assert NOT_ASKED in result_of(await unasked(talk, [call], SAID), call)


@ordinary
@pytest.mark.parametrize("sends", [question, left_over, goal, goal_goes_on])
async def test_no_script_runs(
    talk: Talk, sends: Sends, db: Any, monkeypatch: Any, tmp_path: Any
) -> None:
    await attach_documents(talk, db, monkeypatch, tmp_path)
    await switch(talk)
    (first,) = await talk.post("안녕하세요")
    call = make_document(talk)
    sent = await sends(talk, [call], SAID)

    assert READ_ONLY in result_of(sent, call)
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}


async def test_a_switch_while_a_run_is_answered(
    talk: Talk, unasked: Unasked, meanwhile: dict[int, Any]
) -> None:
    call = called(talk, "write_file")
    await talk.post("안녕하세요")
    asked = 0 if unasked is left_over else 1
    meanwhile[1 + asked] = lambda: switch(talk)
    before, after = (await unasked(talk, [call], SAID))[asked : asked + 2]

    assert "write_file" in tools_of(before)
    assert READ_ONLY in result_of([after], call)
    assert tools_of(after) == READS


async def test_a_switch_while_a_helper_works(talk: Talk, meanwhile: dict[int, Any]) -> None:
    call = called(talk, "write_file")
    await talk.post("안녕하세요")
    meanwhile[2] = lambda: switch(talk)
    sent = await left_over(talk, [CHILD_CALL], [call], SAID, SAID)

    assert READ_ONLY in result_of(sent, call)


async def test_a_switch_after_the_card_was_approved(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    await ask_before("write_file")
    call = called(talk, "write_file")
    await talk.post("안녕하세요")
    await left_over(talk, [call])
    assert (await talk.last()).status == "interrupted"
    await switch(talk)
    monkeypatch.setattr("app.services.moldy_access_run.guard_resume", AsyncMock())
    (after,) = await talk.reply({"type": "approve"})

    assert READ_ONLY in result_of([after], call)


async def test_a_switch_between_a_question_and_its_goal(
    talk: Talk, meanwhile: dict[int, Any]
) -> None:
    meanwhile[1] = lambda: switch(talk)
    await talk.post("안녕하세요")
    asked, first, *_ = await goal_goes_on(talk)

    assert tools_of(asked) > READS and tools_of(first) == READS


async def test_a_question_asked_while_the_chat_was_read_only(talk: Talk, unasked: Unasked) -> None:
    """What was accepted under the limit keeps it. The next question is not held to it."""
    await switch(talk)
    await talk.post("안녕하세요")
    await switch(talk, "standard")
    if unasked is left_over:
        (during,) = await left_over(talk)
        assert tools_of(during) == READS
    (after,) = await talk.post("고마워요")

    assert tools_of(after) > READS


async def test_an_instruction_keeps_the_access_it_was_written_under(talk: Talk) -> None:
    await switch(talk)
    await talk.post("안녕하세요")
    asked = await talk.last()
    await switch(talk, "standard")
    (newer,) = await talk.post("고마워요")
    (after,) = await left_over(talk, written_to=asked)

    assert tools_of(newer) > READS and tools_of(after) == READS


async def test_the_notice_of_a_result_is_no_question(talk: Talk) -> None:
    await talk.post("3분기 매출을 조사해 주세요")
    await talk.give_away()
    await switch(talk)
    await talk.post("안녕하세요")
    await switch(talk, "standard")
    (notice,) = await talk.result()
    (after,) = await message(talk)

    assert tools_of(notice) > READS and tools_of(after) == READS


@pytest.mark.parametrize("mode", ["read_only", "standard"])
async def test_a_message_before_the_first_question(talk: Talk, mode: str) -> None:
    await switch(talk)
    if mode == "standard":
        await switch(talk, mode)
    (first,) = await message(talk)
    (after,) = await talk.post("안녕하세요")

    assert (tools_of(first) == READS) is (mode == "read_only")
    assert shared(first) == shared(after)


async def test_a_chat_that_was_read_only_before(talk: Talk, unasked: Unasked) -> None:
    await switch(talk)
    await switch(talk, "standard")
    (first,) = await talk.post("안녕하세요")
    await unasked(talk)

    assert tools_of(first) > READS
    assert {shared(body) for body in talk.wire.requests} == {shared(first)}


async def test_a_file_of_a_chat_that_was_read_only_before(talk: Talk) -> None:
    await switch(talk)
    await switch(talk, "standard")
    await talk.post("안녕하세요")
    call = called(talk, "write_file")
    await left_over(talk, [call])
    (after,) = await talk.reply({"type": "approve"})

    assert "Updated file" in result_of([after], call)


async def test_a_chat_whose_limit_cannot_be_read(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    await talk.post("안녕하세요")
    call = called(talk, "write_file")
    monkeypatch.setattr(moldy_access_state, "preference", AsyncMock(side_effect=OSError))
    sent = await left_over(talk, [call], SAID)

    assert [tools_of(body) for body in sent] == [READS, READS]
    assert READ_ONLY in result_of(sent, call)


async def before_the_update(talk: Talk, access: dict[str, Any] | None = None) -> None:
    """Nothing in the last run tells of the access that its chat had."""
    last = await talk.last()
    async with TestSession() as own:
        run = await own.get_one(ConversationRun, last.id)
        kept = {k: v for k, v in (run.metadata_json or {}).items() if not k.startswith("moldy_")}
        run.metadata_json = {**kept, **({"moldy_access_v1": access} if access else {})}
        await own.commit()


async def test_a_run_that_waited_since_before_the_update(talk: Talk) -> None:
    await talk.post("안녕하세요")
    await left_over(talk, [QUESTION])
    await before_the_update(talk)
    await switch(talk)
    call = called(talk, "write_file")
    sent = await talk.reply({"type": "respond", "message": "skip"}, answers=([call], SAID))

    assert [tools_of(body) for body in sent] == [READS, READS]
    assert READ_ONLY in result_of(sent, call)


async def test_an_instruction_to_a_run_from_before_the_update(talk: Talk) -> None:
    """The access that such a run was pinned to was no one's: the last question tells it."""
    await switch(talk)
    await switch(talk, "standard")
    (first,) = await talk.post("안녕하세요")
    await left_over(talk)
    await before_the_update(talk, {"epoch": 0, "mode": "standard"})
    (after,) = await left_over(talk)

    assert shared(after) == shared(first)


async def test_a_question_without_a_contract(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "execution_contract_mode", "off")
    await switch(talk)
    call = called(talk, "write_file")
    sent = await question(talk, [call], SAID)

    assert (await talk.last()).execution_contract_version is None
    assert all(tools_of(body) < READS for body in sent)
    assert READ_ONLY in result_of(sent, call)


async def test_a_later_question_without_a_contract(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    await switch(talk)
    await talk.post("안녕하세요")
    monkeypatch.setattr(settings, "execution_contract_mode", "off")
    await switch(talk, "standard")
    (after,) = await question(talk)

    assert "write_file" in tools_of(after)
