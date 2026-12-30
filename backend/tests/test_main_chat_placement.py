"""The main chat tells a recall where it stood, also once it leaves earlier turns out."""

from __future__ import annotations

import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient, Response
from langchain.agents.middleware import ModelRequest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import moldy_budget
from app.agent_runtime.runtime.memory_recall_middleware import MemoryRecallMiddleware
from app.agent_runtime.runtime.placed_context import PlacedRecall
from app.async_tasks import results
from app.chat_recovery.fence import current_run_fence, visible_main_messages
from app.config import settings
from app.conversation_runs.sources import SUBAGENT_RESULT
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.models.model import Model
from app.services import conversation_run_queue_worker
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_queue_launch import launch_claimed_input_here
from app.services.conversation_run_state import transition_run
from tests.anthropic_wire import THINKING, direct_claude, text, tool_use
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import unit_context
from tests.claude_chat import ChatWire, ClaudeChat, keep_chats_here
from tests.claude_requests import misfit_thinking, spoken, texts
from tests.conftest import TEST_USER_ID, TestSession
from tests.feature_setting_helpers import company_allows_independent_work
from tests.login_fixture import fixture_access
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_memory_recall import _save
from tests.test_moldy_self_task import WORK
from tests.test_moldy_sessions import HOME, SESSIONS, request
from tests.test_moldy_sessions import configured as configured
from tests.test_request_prefix_chats import _use_prepared_runs


class MainChat(ClaudeChat):
    async def main(self) -> dict[str, Any]:
        home = (await self.client.get(HOME)).json()
        names = ("main_conversation_id", "main_generation", "context_revision", "checkpoint_id")
        return {name: home[name] for name in names}

    async def post(self, **body: Any) -> Response:
        asked = body.pop("forwardedProps", {}).get("moldy", {})
        moldy = {"main": await self.main(), **asked}
        return await super().post(**body, forwardedProps={"moldy": moldy})

    async def try_again(self, question: str) -> Response:
        """The answer of the server when ``question`` is to be answered again."""
        head, asked, _ = await self._around(question)
        turn = {"operation": "regenerate", "checkpointId": asked, "expectedHead": head}
        props = {"moldy": {"main": await self.main(), **turn}}
        body = ag_ui_run_input(self.id, messages=[], forwardedProps=props)
        return await self.client.post(f"/api/conversations/{self.id}/ag-ui/runs", json=body)

    async def hear_result(self) -> ConversationRun:
        """The run that tells what came of a task, which this gives away and finishes."""
        context = unit_context(TEST_USER_ID)
        work = {
            "request_id": str(uuid.uuid4()),
            "conversation_id": str(self.id),
            "operation": "task.start",
            "typed_args": {"instruction_ref": str((await self.last_run()).id), "format": "text"},
            "main": await self.main(),
        }
        started = await self.client.post(WORK, json=work)
        assert started.is_success, started.text
        async with TestSession() as db:
            job = (await db.scalars(select(IndependentChatJob))).one()
            child = await db.get_one(ConversationRun, job.child_run_id)
            await transition_run(db, child, "running", worker_instance_id="main-chat")
            await transition_run(db, child, "completed")
            assert await results.deliver_result(db, job, context)
            await db.commit()
            claimed = await claim_next_input(db, conversation_id=self.id, context=context)
            assert claimed
            input_id, run_id = claimed.input.id, claimed.run.id
            await db.commit()
        await launch_claimed_input_here(input_id, expected_run_id=run_id)
        run = await self.last_run()
        assert run.id == run_id
        return run


@pytest.fixture
async def main_chat(
    detached_reader: Any,
    client: AsyncClient,
    db: AsyncSession,
    configured: uuid.UUID,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    completed_local_run: None,
    concurrent_sqlite_sessions: None,
) -> AsyncIterator[MainChat]:
    saver = keep_chats_here(monkeypatch, tmp_path)
    model = await db.get_one(Model, configured)
    model.provider, model.model_name = "anthropic", "claude-opus-5-6"
    model.context_window = 1_000_000
    await db.commit()
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    opened = (await client.post(SESSIONS, json=request())).json()
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", False)
    wire = ChatWire()
    with direct_claude(monkeypatch, wire):
        chat, agent = (uuid.UUID(opened[name]) for name in ("conversation_id", "agent_id"))
        yield MainChat(client, chat, agent, saver, wire)


@pytest.fixture
def tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """A company that lets the main chat give work away and hear what came of it."""
    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    monkeypatch.setattr(results, "task_answer", AsyncMock(return_value="조사를 마쳤습니다."))
    monkeypatch.setattr(conversation_run_queue_worker, "async_session", TestSession)


TOPICS = ("매출", "비용", "환율", "재고", "급여", "세금", "배당")
KEPT, WITHDRAWN, NEXT = TOPICS[1:4]


def _recalled(topic: str) -> PlacedRecall:
    return PlacedRecall(topic, "2026-12-30", ((uuid.uuid4(), f"- {topic} 기준"),))


async def test_the_recall_of_a_question_that_two_summaries_replaced(
    main_chat: MainChat, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(moldy_budget, "cap", lambda _: 60_000)
    for topic in TOPICS:
        await _save(db, f"{topic} 기준: {topic} 문서를 따른다")
    await db.commit()
    for topic in TOPICS:
        main_chat.wire.script = [[THINKING, text("답변 " * 6000)]]
        await main_chat.ask(topic)

    summaries = set()
    for asked, sent in enumerate(main_chat.requests):
        said = [text for _, text in spoken(sent) if not text.startswith("답변")]
        first = next(at for at, text in enumerate(said) if text in TOPICS)
        left = TOPICS.index(said[first])
        assert said[first::2] == list(TOPICS[left : asked + 1])
        for recall, topic in zip(said[first - 1 :: 2], TOPICS[left:], strict=False):
            assert recall.startswith("<recalled_memories") and f"{topic} 기준" in recall
        if left:
            summaries.add(left)
            assert sent["messages"][0]["role"] == "assistant" and first == 3
            assert said[1].startswith("<recalled_memories")
            assert f"{TOPICS[left - 1]} 기준" in said[1]
    assert len(summaries) >= 2
    assert not misfit_thinking(main_chat.requests)


async def _withdraw(db: AsyncSession, run: ConversationRun) -> None:
    """The turn stands on the result of a task that nobody may read any more."""
    await db.execute(
        update(ConversationRunInput)
        .where(ConversationRunInput.run_id == run.id)
        .values(source=SUBAGENT_RESULT)
    )
    await db.commit()


async def _ask_and_withdraw_one(
    main_chat: MainChat, db: AsyncSession, topics: tuple[str, ...]
) -> None:
    for topic in topics:
        await _save(db, f"{topic} 기준: {topic} 문서를 따른다")
    await db.commit()
    for topic in topics:
        main_chat.wire.script = [[THINKING, text("답변 " * 6000)]]
        run = await main_chat.ask(topic)
        if topic == WITHDRAWN:
            assert f"{WITHDRAWN} 기준" in str(main_chat.requests[-1])
            await _withdraw(db, run)


def _summed_up_to_the_withdrawn_one(request: dict[str, Any]) -> bool:
    """The summary ends with the withdrawn question, and the recall before that one follows."""
    summary, recall, _, first, *_ = [text for _, text in spoken(request)]
    return summary not in TOPICS and f"{KEPT} 기준" in recall and first == NEXT


async def test_the_recall_of_a_withdrawn_question_does_not_come_back_after_a_summary(
    main_chat: MainChat, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(moldy_budget, "cap", lambda _: 60_000)
    await _ask_and_withdraw_one(main_chat, db, TOPICS)

    after = main_chat.requests[TOPICS.index(NEXT) :]
    assert not any(f"{WITHDRAWN} 기준" in str(request) for request in after)
    assert any(_summed_up_to_the_withdrawn_one(request) for request in after)


@pytest.mark.usefixtures("tasks")
async def test_a_result_notice_does_not_bring_that_recall_back_either(
    main_chat: MainChat, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(moldy_budget, "cap", lambda _: 60_000)
    await _ask_and_withdraw_one(main_chat, db, TOPICS[:5])
    main_chat.wire.script = [[THINKING, text("조사를 마쳤습니다.")]]
    await main_chat.hear_result()

    assert f"{WITHDRAWN} 기준" not in str(main_chat.requests[-1])
    assert _summed_up_to_the_withdrawn_one(main_chat.requests[-1])


@pytest.mark.parametrize("prepared", [False, True])
async def test_a_withdrawn_turn_stays_out_when_later_questions_are_asked_again(
    main_chat: MainChat, db: AsyncSession, prepared: bool
) -> None:
    """Also in a chat that has branched before, where a run reads the branch it writes."""
    if prepared:
        await _use_prepared_runs(main_chat)
    for topic in TOPICS:
        await _save(db, f"{topic} 기준: {topic} 문서를 따른다")
    await db.commit()
    await main_chat.ask(KEPT)
    main_chat.wire.script = [[THINKING, text("숨길 답변")]]
    await _withdraw(db, await main_chat.ask(WITHDRAWN))
    assert f"{WITHDRAWN} 기준" in str(main_chat.requests[-1])

    edited, again, last = TOPICS[4:7]
    turns: list[tuple[Any, ...]] = [
        (main_chat.ask, NEXT),
        (main_chat.regenerate, NEXT),
        (main_chat.edit, NEXT, edited),
        (main_chat.regenerate, edited),
        (main_chat.edit, edited, again),
        (main_chat.ask, last),
    ]
    for number, (turn, *questions) in enumerate(turns):
        call = tool_use("current_datetime", {}, f"toolu_later_{number}")
        main_chat.wire.script = [[THINKING, call], [THINKING, text("이어진 답변")]]
        sent = len(main_chat.requests)
        await turn(*questions)
        first, second = main_chat.requests[sent:]
        assert texts(first)[-1] == questions[-1]
        assert second["messages"][-1]["content"][0]["tool_use_id"] == call["id"]
        for body in (first, second):
            assert KEPT in texts(body)
            assert WITHDRAWN not in str(body) and "숨길 답변" not in str(body)
    assert not misfit_thinking(main_chat.requests)
    assert {run.llm_path == "lease" for run in await main_chat.runs()} == {prepared}


@pytest.mark.parametrize("prepared", [False, True])
async def test_a_branch_that_waits_for_approval_reads_on_after_it(
    main_chat: MainChat, db: AsyncSession, prepared: bool
) -> None:
    """The run that goes on is another one, and the branch is the selected one by then."""
    if prepared:
        await _use_prepared_runs(main_chat)
    await main_chat.ask(KEPT)
    main_chat.wire.script = [[THINKING, text("숨길 답변")]]
    await _withdraw(db, await main_chat.ask(WITHDRAWN))
    await main_chat.ask(NEXT)
    edited, last = TOPICS[4:6]
    sent = len(main_chat.requests)
    await main_chat.ask_before("current_datetime")
    for turn in (
        main_chat.regenerate(NEXT),
        main_chat.edit(NEXT, edited),
        main_chat.regenerate(edited),
    ):
        calls = [tool_use("current_datetime", {}, f"toolu_{uuid.uuid4().hex}") for _ in range(2)]
        main_chat.wire.script = [[THINKING, call] for call in calls]
        assert (await turn).status == "interrupted"
        for call, status in zip(calls, ("interrupted", "completed"), strict=True):
            assert (await main_chat.resume({"type": "approve"})).status == status
            assert main_chat.requests[-1]["messages"][-1]["content"][0]["tool_use_id"] == call["id"]
    await main_chat.ask_before()
    await main_chat.ask(last)
    for body in main_chat.requests[sent:]:
        assert KEPT in texts(body)
        assert WITHDRAWN not in str(body) and "숨길 답변" not in str(body)
    assert not misfit_thinking(main_chat.requests)
    assert {run.llm_path == "lease" for run in await main_chat.runs()} == {prepared}


async def test_only_a_run_that_branches_reads_on_from_where_it_left_the_chat(
    main_chat: MainChat, db: AsyncSession
) -> None:
    """A run that goes on after an approval names a checkpoint too, and reads the selected one."""
    await main_chat.ask(KEPT)
    await _withdraw(db, await main_chat.ask(WITHDRAWN))
    await main_chat.ask(NEXT)
    await main_chat.regenerate(NEXT)
    selected = {message.id for message in await main_chat.stored()}
    seen: list[frozenset[str] | None] = []

    async def look() -> None:
        fence = current_run_fence()
        assert fence and fence.fork_source == "regenerate"
        for run in (fence, replace(fence, fork_source=None)):
            seen.append(await visible_main_messages(run))

    main_chat.wire.meanwhile[len(main_chat.requests) + 1] = look
    await main_chat.regenerate(NEXT)
    branch = {message.id for message in await main_chat.stored()}
    branching, other = seen
    assert branching and branching & (branch - selected) and not branching & (selected - branch)
    assert other and other & (selected - branch) and not other & (branch - selected)


@pytest.mark.parametrize("prepared", [False, True])
async def test_an_answer_that_went_away_with_a_result_is_not_written_again(
    main_chat: MainChat, tasks: None, db: AsyncSession, prepared: bool
) -> None:
    """The person learns why before a run starts, and can still change the question."""
    if prepared:
        await _use_prepared_runs(main_chat)
    await main_chat.ask(KEPT)
    main_chat.wire.script = [[THINKING, text("조사를 마쳤습니다.")]]
    heard = await main_chat.hear_result()
    main_chat.wire.script = [[THINKING, text("조사 결과로 쓴 답변")]]
    await main_chat.ask(NEXT)
    again = await main_chat.regenerate(NEXT)
    await db.execute(
        update(ConversationRunInput)
        .where(ConversationRunInput.run_id == heard.id)
        .values(sender_task_id=None)
    )
    await db.commit()

    sent = len(main_chat.requests)
    refused = await main_chat.try_again(NEXT)
    assert refused.status_code == 409
    assert refused.json()["error"]["code"] == "MOLDY_CONTEXT_CHANGED"
    assert (await main_chat.last_run()).id == again.id and len(main_chat.requests) == sent

    edited, last = TOPICS[4:6]
    assert (await main_chat.edit(NEXT, edited)).status == "completed"
    await main_chat.regenerate(edited)
    await main_chat.ask(last)
    for body in main_chat.requests[sent:]:
        assert KEPT in texts(body) and "조사" not in str(body["messages"])
    assert {run.llm_path == "lease" for run in await main_chat.runs()} == {prepared}


def test_a_withdrawn_question_takes_its_recall_along() -> None:
    chat: list[AnyMessage] = [
        message
        for topic in TOPICS[:4]
        for message in (HumanMessage(topic, id=topic), AIMessage("답변", id=f"{topic} 답변"))
    ]
    step = MemoryRecallMiddleware([_recalled(topic) for topic in TOPICS[:4]])

    def sent(messages: list[AnyMessage]) -> list[str]:
        request = ModelRequest(
            model=FakeListChatModel(responses=[]),
            messages=messages,
            state={"messages": chat},
        )
        return [
            message.text.splitlines()[1] if message.name else message.text
            for message in step.wrap_model_call(request, lambda final: final.messages)
            if message.type == "human"
        ]

    assert sent(chat[2:]) == [t for topic in TOPICS[1:4] for t in (f"- {topic} 기준", topic)]
    summary = AIMessage("앞선 2개 메시지의 주제 발췌입니다.")
    assert sent([summary, *chat[2:4], *chat[6:]]) == [
        "- 매출 기준",
        *(t for topic in ("비용", "재고") for t in (f"- {topic} 기준", topic)),
    ]
