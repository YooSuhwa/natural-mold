"""Every request of a chat starts with the one before it, and no thinking in it is refused."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import deepagents.graph as deepagents_graph
import pytest
from deepagents.middleware import subagents
from deepagents.middleware.unsupported_content import UnsupportedContentMiddleware
from httpx import AsyncClient
from langchain.agents import create_agent
from langchain.agents.middleware import AgentMiddleware
from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import document_tools
from app.agent_runtime.runtime import prompt_layers
from app.agent_runtime.runtime.tool_result_boundary import SLOT
from app.agent_runtime.runtime_policy import (
    ReferencePolicyV1,
    RuntimePolicyV1,
    runtime_policy_to_json,
)
from app.config import settings
from app.conversation_runs import site
from app.database import Base
from app.jobs import registry
from app.models.agent import Agent
from app.models.approval_request import ApprovalRequest
from app.models.conversation_goal import ConversationGoal
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.memory import AgentMemorySettings, MemoryRecallRun, MemoryRecord
from app.models.model import Model
from app.schemas.conversation_gate import DetectionAction
from app.schemas.conversation_graph_input import THINKING_PREFIX
from app.services import conversation_goal_worker, memory_recall
from app.services.conversation_goal_worker import GOAL_CONTINUE
from app.services.memory_lifecycle import purge_records
from app.services.regeneration_resume import REGENERATED_KEY
from tests.agent_avatar_support import png_bytes
from tests.anthropic_wire import REDACTED, THINKING, text, tool_use
from tests.claude_chat import ClaudeChat, open_claude_chat, summarize_at
from tests.claude_requests import (
    Request,
    kept_thinking,
    misfit_thinking,
    rewritten,
    texts,
    uncached_ends,
)
from tests.conftest import TestSession
from tests.feature_setting_helpers import set_company_default
from tests.test_approval_inbox import _url
from tests.test_chat_steer_routes import steer_envelope
from tests.test_conversation_reference import _conversation
from tests.test_conversation_run_queue_protocol import queued_turn
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_legacy_run_handoff import _run_worker
from tests.test_memory_recall import _save

SALES = "매출 단위를 알려 줘"
COST = "비용 항목을 정리해 줘"
RATE = "환율 기준을 확인해 줘"
MEMORIES = {
    SALES: "매출 단위: 백만 원",
    COST: "비용 항목: 인건비, 임차료 순서",
    RATE: "환율 기준: 분기 평균",
}


def _working_runs() -> list[asyncio.Task[Any]]:
    """A run looks for the next one after it has ended, and still reads the database then."""
    return [task for task in asyncio.all_tasks() if task.get_name().startswith("conversation-run-")]


@pytest.fixture
async def chat(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    completed_local_run: None,
    concurrent_sqlite_sessions: None,
) -> AsyncIterator[ClaudeChat]:
    monkeypatch.setattr(settings, "guardrail_pii_model_url", "")
    async with open_claude_chat(client, monkeypatch, tmp_path) as opened:
        for memory in MEMORIES.values():
            await _save(db, memory)
        await db.commit()
        yield opened
        async with asyncio.timeout(30):
            while tasks := _working_runs():
                await asyncio.wait(tasks)


def _recalls(request: Request) -> list[str]:
    return [text for text in texts(request) if text.startswith("<recalled_memories")]


def _notes(request: Request) -> int:
    return sum(text.startswith("## 재생성 요청") for text in texts(request))


def _by_agent(chat: ClaudeChat) -> tuple[list[Request], list[Request]]:
    """The requests of the chat's own agent and those of its helper."""
    helpers = [one for one in chat.requests if "자료를 찾는 도우미" in str(one["system"])]
    return [one for one in chat.requests if one not in helpers], helpers


def _changed_from(chat: ClaudeChat, *numbers: int) -> None:
    """Only the requests of these numbers do not start with the one before them."""
    assert list(changed := rewritten(chat.requests)) == list(numbers), changed
    assert not misfit_thinking(chat.requests)
    assert not uncached_ends(chat.requests)


async def _ask_all(chat: ClaudeChat) -> None:
    for question in MEMORIES:
        await chat.ask(question)


@pytest.mark.parametrize("run", ["ordinary", "prepared", "with-linked-agent"])
@pytest.mark.parametrize("protected", [False, True], ids=["open", "protected"])
async def test_no_step_of_moldy_changes_a_request_after_it_was_checked(
    chat: ClaudeChat, run: str, protected: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Holds for the agent, its linked agent and both helpers of Moldy. The one step that Deep
    Agents puts behind them only replaces files that the model cannot take."""
    if run == "prepared":
        await _use_prepared_runs(chat)
    if protected:
        await chat.protect("redact")
    helpers = {"general-purpose"}
    if run == "with-linked-agent":
        helpers |= {await chat.add_helper(), "temporary-researcher"}
    built: dict[str | None, list[Any]] = {}

    def building(*given: Any, **options: Any) -> Any:
        built[options.get("name")] = list(options["middleware"])
        return create_agent(*given, **options)

    for module in (deepagents_graph, subagents):
        monkeypatch.setattr(module, "create_agent", building)
    assert ((await chat.ask(SALES)).llm_path == "lease") is (run != "ordinary")

    assert helpers < set(built)
    for name, stack in built.items():
        at = [step.name for step in stack].index(SLOT)
        behind = [step for step in stack[at + 1 :] if _wraps_the_model(step)]
        assert all(isinstance(step, UnsupportedContentMiddleware) for step in behind), name


def _wraps_the_model(step: AgentMiddleware[Any, Any, Any]) -> bool:
    return type(step).awrap_model_call is not AgentMiddleware.awrap_model_call


async def test_each_question_keeps_its_recall_in_front(chat: ClaudeChat) -> None:
    await _ask_all(chat)

    _changed_from(chat)
    said = texts(chat.requests[-1])
    for question, memory in MEMORIES.items():
        recall = said[said.index(question) - 1]
        assert recall.startswith("<recalled_memories date=") and memory in recall
    assert len(kept_thinking(chat.requests[-1])) == 5


def _adds(chat: ClaudeChat, words: str) -> Callable[[], Awaitable[None]]:
    async def add() -> None:
        body = steer_envelope(chat.id, (await chat.runs())[-1].id, text=words)
        sent = await chat.client.post(f"/api/conversations/{chat.id}/ag-ui/runs", json=body)
        assert sent.status_code == 200, sent.text

    return add


async def test_an_instruction_added_while_a_run_works(chat: ClaudeChat) -> None:
    chat.wire.meanwhile[2] = _adds(chat, "광고비는 빼 줘")
    await _ask_all(chat)

    _changed_from(chat)
    said = texts(chat.requests[-1])
    assert "광고비는 빼 줘" in said
    assert MEMORIES[COST] in said[said.index(COST) - 1]


async def _use_prepared_runs(chat: ClaudeChat) -> None:
    """An agent without these answers in a prepared run."""
    alone = RuntimePolicyV1(version=1, reference=ReferencePolicyV1(past_conversations=False))
    async with TestSession() as db:
        (await db.get_one(Agent, chat.agent_id)).runtime_policy = runtime_policy_to_json(alone)
        db.add(AgentMemorySettings(agent_id=chat.agent_id, memory_policy_override="off"))
        await db.commit()


@pytest.mark.parametrize("prepared", [False, True])
async def test_an_answer_written_again(chat: ClaudeChat, prepared: bool) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    await chat.ask(SALES)
    await chat.ask(COST)
    recalled = _recalls(chat.requests[-1])
    await chat.regenerate(COST)
    await chat.ask(RATE)

    _changed_from(chat, 4, 6)
    for request in chat.requests[4:6]:
        said = texts(request)
        assert said[-2].startswith("## 재생성 요청") and "답변 3" in said[-2]
        assert "바로 아래 질문의 답을 다시" in said[-2]
        assert said[-1] == COST and _recalls(request) == recalled
        assert "재생성" not in str(request["system"])
    assert not any("## 재생성 요청" in text for text in texts(chat.requests[6]))
    assert "재생성" not in str(await chat.stored())
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


@pytest.mark.parametrize("run", ["ordinary", "prepared", "protected"])
async def test_the_answer_to_something_added_is_written_again(chat: ClaudeChat, run: str) -> None:
    if run == "prepared":
        await _use_prepared_runs(chat)
    if run == "protected":
        await chat.protect("redact")
    added = "환율 기준도 알려 줘"
    unit, rate = [THINKING, text("백만 원입니다.")], [THINKING, text("분기 평균입니다.")]
    chat.wire.script = [unit, rate]
    chat.wire.meanwhile[0] = _adds(chat, added)
    await chat.ask(SALES)
    await chat.ask_before("current_datetime")
    assert (await chat.regenerate(added)).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"

    first, resumed = (texts(request) for request in chat.requests[2:4])
    note = first[first.index(SALES) - 1]
    assert "추가한 말의 답을 다시" in note and note.endswith("분기 평균입니다.")
    assert resumed[: len(first)] == first
    assert {made.llm_path == "lease" for made in await chat.runs()} == {run == "prepared"}


@pytest.mark.parametrize("protected", [False, True])
async def test_a_question_and_what_was_added_before_its_answer_are_answered_again(
    chat: ClaudeChat, protected: bool
) -> None:
    if protected:
        await chat.protect("redact")
    added = "환율 기준도 알려 줘"
    chat.wire.script = [
        [THINKING, tool_use("current_datetime", {}, "toolu_day")],
        [THINKING, text("백만 원이고 분기 평균입니다.")],
        [THINKING, text("분기 평균이고 백만 원입니다.")],
    ]
    chat.wire.meanwhile[0] = _adds(chat, added)
    await chat.ask(SALES)
    assert (await chat.regenerate(added)).status == "completed"

    said = texts(chat.requests[-1])
    assert "바로 아래 질문의 답을 다시" in said[said.index(SALES) - 1]
    assert said[-1] == added and _notes(chat.requests[-1]) == 1


@pytest.mark.parametrize("prepared", [False, True])
async def test_an_answer_written_again_that_waits_twice_for_approval(
    chat: ClaudeChat, prepared: bool
) -> None:
    if prepared:
        await _use_prepared_runs(chat)
    chat.wire.script = [[THINKING, text("긴 답변. " * 400)]]
    await chat.ask(COST)
    await chat.ask_before("current_datetime")
    again = [THINKING, tool_use("current_datetime", {}, "toolu_again")]
    chat.wire.script = [again, [THINKING, tool_use("current_datetime", {}, "toolu_more")]]
    assert (await chat.regenerate(COST)).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"
    await chat.ask_before()
    await chat.ask(RATE)

    _changed_from(chat, 1, 4)
    for request in chat.requests[1:4]:
        said = texts(request)
        assert said[1].startswith("## 재생성 요청") and said[1].endswith("긴 답변.\n...")
        assert said[2] == COST
    assert not any("## 재생성 요청" in text for text in texts(chat.requests[4]))
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


@pytest.mark.parametrize("by_worker", [False, True])
async def test_an_answer_written_again_that_is_approved_from_the_approval_inbox(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, by_worker: bool
) -> None:
    await chat.ask(COST)
    await chat.ask_before("current_datetime")
    assert (await chat.regenerate(COST)).status == "interrupted"
    async with TestSession() as db:
        (row,) = (await db.scalars(select(ApprovalRequest))).all()
    monkeypatch.setattr(registry, "_TYPES", dict(registry._TYPES))
    monkeypatch.setattr(site, "_seen", {})
    monkeypatch.setattr(settings, "chat_run_execution", "worker" if by_worker else "api")
    worker = await _run_worker() if by_worker else None
    choice = {"decisions": [{"type": "approve"}]}
    sent = await chat.client.post(_url(row), json=choice)
    assert sent.status_code == 200, sent.text
    if worker:
        assert await worker.run_once() == 1
        await worker.drain()
    assert (await chat.last_run()).status == "completed"

    assert [_notes(request) for request in chat.requests] == [0, 0, 1, 1]
    _changed_from(chat, 2)


@pytest.mark.parametrize("known", ["nothing", "a lost answer"])
async def test_an_answer_written_again_goes_on_without_the_note_it_cannot_restore(
    chat: ClaudeChat, known: str
) -> None:
    await chat.ask(COST)
    await chat.ask_before("current_datetime")
    waiting = await chat.regenerate(COST)
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, waiting.id)
        kept = dict(run.metadata_json or {})
        source = kept.pop(REGENERATED_KEY)
        lost = {REGENERATED_KEY: {**source, "checkpoint_id": str(uuid.uuid4())}}
        run.metadata_json = {**kept, **(lost if known == "a lost answer" else {})}
        await db.commit()
    assert (await chat.resume({"type": "approve"})).status == "completed"

    assert [_notes(request) for request in chat.requests[2:]] == [1, 0]
    assert not misfit_thinking(chat.requests)


async def test_an_answer_saved_before_the_check_is_checked_whenever_the_note_repeats_it(
    chat: ClaudeChat,
) -> None:
    said = "담당자 연락처는 010-1234-5678입니다. " + "비용은 12억입니다. " * 200
    chat.wire.script = [[text(said)]]
    await chat.ask(COST)
    await chat.protect("redact")
    await chat.ask_before("current_datetime")
    assert (await chat.regenerate(COST)).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"

    notes = [[t for t in texts(r) if t.startswith("## 재생성")] for r in chat.requests[1:]]
    assert len(notes) == 2 and notes[0] == notes[1]
    assert "12억" in notes[0][0] and "010-1234-5678" not in str(chat.requests[1:])


async def test_a_resumed_answer_whose_own_recall_was_not_recorded(chat: ClaudeChat) -> None:
    await chat.ask(COST)
    await chat.ask_before("current_datetime")
    waiting = await chat.regenerate(COST)
    async with TestSession() as db:
        await db.execute(delete(MemoryRecallRun).where(MemoryRecallRun.run_id == str(waiting.id)))
        await _save(db, "비용 항목: 광고비는 따로 적는다")
        await db.commit()
    await chat.resume({"type": "approve"})

    first, *again = [_recalls(request) for request in chat.requests[1:]]
    assert first and all(recalled == first for recalled in again)
    async with TestSession() as db:
        rows = (await db.scalars(select(MemoryRecallRun))).all()
    assert str(waiting.id) in {row.run_id for row in rows}
    (question,) = {row.question_message_id for row in rows}
    assert question


async def test_an_answer_written_again_whose_helper_waits_for_approval(chat: ClaudeChat) -> None:
    helper = await chat.add_helper("current_datetime")
    chat.wire.script = [[THINKING, text("첫 답변")]]
    await chat.ask(COST)
    work = {"subagent_type": helper, "description": "비용 자료를 찾아 줘"}
    chat.wire.script = [[THINKING, tool_use("task", work, "toolu_task")]]
    assert (await chat.regenerate(COST)).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"
    await chat.ask(RATE)

    mine, helpers = _by_agent(chat)
    assert list(rewritten(mine)) == [1, 3] and not rewritten(helpers)
    assert not misfit_thinking(chat.requests)
    assert [_notes(request) for request in mine] == [0, 1, 1, 0, 0]
    assert len(helpers) == 2 and not any(_notes(one) or _recalls(one) for one in helpers)


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("protection", ["redact", "block"])
async def test_a_chat_that_checks_personal_data(
    chat: ClaudeChat, protection: DetectionAction, prepared: bool
) -> None:
    """Such a chat saves no thinking, so nothing in it can be refused."""
    await chat.protect(protection)
    if prepared:
        await _use_prepared_runs(chat)
    await chat.ask(SALES)
    await chat.ask(COST)
    await chat.ask_before("current_datetime")
    assert (await chat.regenerate(COST)).status == "interrupted"
    assert (await chat.resume({"type": "approve"})).status == "completed"
    await chat.ask_before()
    await chat.ask(RATE)

    _changed_from(chat, 4, 6)
    assert [_notes(request) for request in chat.requests] == [0, 0, 0, 0, 1, 1, 0, 0]
    assert not any(map(kept_thinking, chat.requests))
    said = texts(chat.requests[-1])
    for question, memory in MEMORIES.items():
        assert memory in said[said.index(question) - 1]
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("protection", ["redact", "block"])
async def test_a_chat_that_begins_to_check_personal_data_after_it_saved_thinking(
    chat: ClaudeChat, protection: DetectionAction, prepared: bool
) -> None:
    """Nobody checked that thinking, so neither the model nor the screen gets it from then on."""
    if prepared:
        await _use_prepared_runs(chat)
    secret = "old-private-thought"
    thought = {**THINKING, "thinking": secret}
    looks_up = tool_use("current_datetime", {}, "toolu_first")
    chat.wire.script = [
        [thought, text("찾아보겠습니다."), looks_up],
        [thought, text("백만 원 단위입니다.")],
        [REDACTED, {**looks_up, "id": "toolu_second"}],
        [thought],
    ]
    await chat.ask(SALES)
    await chat.ask(COST)
    assert secret in str(await chat.stored())
    before = len(chat.requests)

    await chat.protect(protection)
    shown = []
    for question in (RATE, "그대로 이어서 정리해 줘"):
        asked = [{"id": str(uuid.uuid4()), "role": "user", "content": question}]
        shown.append((await chat.post(messages=asked)).text)
        assert (await chat.last_run()).status == "completed"
    screen = await chat.client.get(f"/api/conversations/{chat.id}/ag-ui/snapshot")
    assert screen.status_code == 200, screen.text

    said = texts(chat.requests[-1])
    for kept in (str(chat.requests[-1]), screen.text):
        assert "백만 원 단위입니다." in kept
    assert [text for text in said if text in MEMORIES] == [SALES, COST, RATE]
    assert not any(map(kept_thinking, chat.requests[before:]))
    for private in (secret, "thought-"):
        assert private not in str(chat.requests[before:]) + "".join(shown) + screen.text
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


async def test_a_question_that_waited_in_line(chat: ClaudeChat) -> None:
    waiting: list[asyncio.Task[Any]] = []

    async def line_up() -> None:
        body = queued_turn(chat.id, str(uuid.uuid4()), COST)
        path = f"/api/conversations/{chat.id}/ag-ui/runs"
        waiting.append(asyncio.create_task(chat.client.post(path, json=body)))
        async with asyncio.timeout(30):
            while True:
                async with TestSession() as db:
                    rows = await db.scalars(select(ConversationRunInput))
                    if any(row.status == "pending" for row in rows):
                        return
                await asyncio.sleep(0.02)

    chat.wire.meanwhile[0] = line_up
    await chat.ask(SALES)
    assert (await waiting[0]).status_code == 200
    await chat.last_run()
    await chat.ask(RATE)

    _changed_from(chat)
    said = texts(chat.requests[-1])
    for question, memory in MEMORIES.items():
        assert memory in said[said.index(question) - 1]


async def test_a_helper_reads_none_of_the_texts_of_the_chat(chat: ClaudeChat) -> None:
    helper = await chat.add_helper()
    for question in MEMORIES:
        work = {"subagent_type": helper, "description": f"{question} 자료를 찾아 줘"}
        found = [THINKING, text("자료를 찾았습니다.")]
        chat.wire.script = [[THINKING, tool_use("task", work, f"toolu_{question[:2]}")], found]
        await chat.ask(question)

    mine, helpers = _by_agent(chat)
    assert len(helpers) == 3 and not any(map(_recalls, helpers))
    assert not rewritten(mine) and not misfit_thinking(chat.requests)
    assert len(_recalls(mine[-1])) == 3 and len(kept_thinking(mine[-1])) == 5


@pytest.mark.parametrize("ordinary", ["regenerate", "resume"])
async def test_a_chat_with_a_helper_that_leaves_its_prepared_runs(
    chat: ClaudeChat, ordinary: str
) -> None:
    """Only prepared runs have the team tools. No request takes thinking to other tools."""
    await chat.add_helper()
    if ordinary == "resume":
        await chat.ask_before("current_datetime")
    await chat.ask(SALES)
    if ordinary == "resume":
        await chat.resume({"type": "approve"})
        await chat.ask_before()
    else:
        await chat.regenerate(SALES)
    await chat.ask(COST)
    await chat.ask(RATE)

    paths = [(run.source, run.llm_path) for run in await chat.runs()]
    assert paths == [("chat", "lease"), (ordinary, "ordinary"), *[("chat", "lease")] * 2]
    assert not misfit_thinking(chat.requests)
    assert kept_thinking(chat.requests[-1])


async def test_a_chat_that_no_longer_sends_its_first_pictures(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(document_tools, "MAX_IMAGES_PER_CALL", 2)
    async with TestSession() as db:
        await db.execute(update(Model).values(supports_vision=True))
        await db.commit()
    for number, question in enumerate([*MEMORIES, "그대로 이어서 정리해 줘"]):
        sent = await chat.client.post(
            "/api/uploads",
            files={"file": (f"{number}.png", png_bytes(color=(number, 0, 0)), "image/png")},
        )
        await chat.ask(question, attachmentIds=[sent.json()["id"]])

    assert 0 < str(chat.requests[-1]["messages"]).count("'type': 'image'") < 4
    assert not misfit_thinking(chat.requests) and all(map(kept_thinking, chat.requests[1::2]))
    said = texts(chat.requests[-1])
    for question, memory in MEMORIES.items():
        assert any(memory in told for told in said[: said.index(question)][-2:])


async def test_a_question_that_was_edited(chat: ClaudeChat) -> None:
    await chat.ask(SALES)
    await chat.ask(COST)
    await chat.edit(COST, RATE)

    _changed_from(chat, 4)
    said = texts(chat.requests[-1])
    assert COST not in said and MEMORIES[RATE] in said[said.index(RATE) - 1]
    assert MEMORIES[SALES] in said[said.index(SALES) - 1]


@pytest.mark.parametrize("change", ["erase", "edit"])
async def test_a_memory_that_changed_is_gone_from_the_next_run(
    chat: ClaudeChat, change: str
) -> None:
    await chat.ask(SALES)
    await chat.ask(COST)
    async with TestSession() as db:
        row = await db.scalar(select(MemoryRecord).where(MemoryRecord.content == MEMORIES[COST]))
        assert row
        if change == "edit":
            row.content = "비용 항목: 임차료, 인건비 순서"
        else:
            await purge_records(db, [row], erase=True)
        await db.commit()
    await chat.ask(RATE)

    _changed_from(chat, 4)
    said = "".join(texts(chat.requests[-1]))
    assert MEMORIES[COST] not in said and ("임차료, 인건비" in said) is (change == "edit")
    assert kept_thinking(chat.requests[4]) == ["thought-0", "thought-1"]


@pytest.mark.parametrize("prepared", [False, True])
async def test_earlier_recalls_that_could_not_be_read_for_one_run(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, prepared: bool
) -> None:
    """Claude refuses thinking whose earlier content changed, so it has to go as well."""
    if prepared:
        await _use_prepared_runs(chat)
    await chat.ask(SALES)
    read = memory_recall.placed_recalls

    async def only_own(*args: Any, alone: bool = False) -> Any:
        if not alone:
            raise OSError
        return await read(*args, alone=True)

    with monkeypatch.context() as broken:
        broken.setattr(memory_recall, "placed_recalls", only_own)
        await chat.ask(COST)
    await chat.ask(RATE)

    _changed_from(chat, 2, 4)
    assert [len(_recalls(chat.requests[at])) for at in (1, 2, 3, 4)] == [1, 1, 1, 3]
    assert kept_thinking(chat.requests[2]) == []
    assert kept_thinking(chat.requests[4]) == ["thought-0", "thought-1"]
    assert {run.llm_path == "lease" for run in await chat.runs()} == {prepared}


async def test_a_question_that_recalled_nothing_is_written_again_without_a_recall(
    chat: ClaudeChat,
) -> None:
    await chat.ask("배포 순서를 알려 줘")
    async with TestSession() as db:
        await _save(db, "배포 순서: 검증, 승인, 배포")
        await db.commit()
    await chat.regenerate("배포 순서를 알려 줘")
    assert not any(map(_recalls, chat.requests))

    await chat.ask("배포 순서를 다시 알려 줘")
    assert len(_recalls(chat.requests[-1])) == 1 and not misfit_thinking(chat.requests)


async def test_the_instructions_of_the_agent_changed(chat: ClaudeChat) -> None:
    await chat.ask(SALES)
    async with TestSession() as db:
        (await db.get_one(Agent, chat.agent_id)).system_prompt += " 표 아래에 기준일을 적습니다."
        await db.commit()
    await chat.ask(COST)

    _changed_from(chat, 2)
    assert kept_thinking(chat.requests[2]) == []
    assert kept_thinking(chat.requests[3]) == ["thought-2"]


@pytest.mark.parametrize("started", ["now", "before"], ids=["same-release", "older-release"])
async def test_a_run_that_waited_for_approval(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, started: str
) -> None:
    """An older release kept neither the question of a recall nor the digest of an answer."""
    await chat.ask_before("current_datetime")
    with monkeypatch.context() as older:
        if started == "before":
            older.setattr(prompt_layers, "astamped", AsyncMock(side_effect=lambda *given: given[0]))
        assert (await chat.ask(SALES)).status == "interrupted"
    if started == "before":
        async with TestSession() as db:
            await db.execute(update(MemoryRecallRun).values(question_message_id=None))
            await db.commit()
    await chat.resume({"type": "approve"})
    await chat.ask(COST)

    _changed_from(chat)
    said = texts(chat.requests[-1])
    assert MEMORIES[SALES] in said[said.index(SALES) - 1]
    kept = ["thought-1"] if started == "before" else ["thought-0", "thought-1"]
    assert kept_thinking(chat.requests[2]) == kept


async def test_a_chat_that_was_summarized_twice(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    summarize_at(monkeypatch, 9, keep=4)
    for question in (SALES, COST, RATE, "그대로 이어서 정리해 줘"):
        await chat.ask(question)

    asked = [one for one in chat.requests if one.get("tools")]
    summaries = [one for one in chat.requests if not one.get("tools")]
    assert len(summaries) == 2 and "recalled_memories" not in str(summaries)
    assert list(rewritten(asked)) == [4, 6]
    assert not misfit_thinking(chat.requests)
    for request, last, question in ((asked[5], COST, RATE), (asked[7], RATE, None)):
        said = texts(request)
        assert said[0].startswith("Here is a summary")
        assert MEMORIES[last] in said[1] and said[1].startswith("<recalled_memories")
        assert question is None or MEMORIES[question] in said[said.index(question) - 1]
    assert [len(_recalls(request)) for request in asked[5::2]] == [2, 1]


async def _tell_goal(chat: ClaudeChat, title: str, revision: int) -> None:
    criteria = [{"kind": "nonempty_file", "logical_path": "report.md"}]
    body = {"expected_revision": revision, "title": title, "criteria": criteria}
    sent = await chat.client.put(f"/api/conversations/{chat.id}/goal", json=body)
    assert sent.status_code == 200, sent.text


async def _goal_given_up() -> int:
    async with asyncio.timeout(30):
        while True:
            async with TestSession() as db:
                goal = await db.scalar(select(ConversationGoal))
                assert goal
                if goal.status == "blocked":
                    return goal.revision
            await asyncio.sleep(0.02)


@pytest.mark.parametrize("protection", [None, "redact", "block"])
async def test_a_goal_that_was_edited(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch, protection: DetectionAction | None
) -> None:
    """A chat that checks personal data has no runs that continue the goal."""
    set_company_default(monkeypatch, "chat.goals", True)
    if protection:
        await chat.protect(protection)
    await _tell_goal(chat, "보고서 완성", 0)
    await chat.ask(SALES)
    revision = await _goal_given_up()
    await _tell_goal(chat, "보고서를 두 쪽으로 완성", revision)
    await chat.ask(COST)
    await _goal_given_up()

    _changed_from(chat)
    said = texts(chat.requests[-1])
    goals = [at for at, text in enumerate(said) if text.startswith('{"goal"')]
    assert ["두 쪽으로" in said[at] for at in goals] == [False, True]
    assert goals[0] < said.index(SALES) < goals[1] < said.index(COST)
    assert (said.count(GOAL_CONTINUE) >= 2) is (protection is None)
    assert '{"goal"' not in str(await chat.stored())


async def test_a_turn_that_an_older_release_reserved_for_a_goal(
    chat: ClaudeChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It repeated the goal itself in place of the sentence that asks to go on."""
    set_company_default(monkeypatch, "chat.goals", True)
    reserved = '{"goal": "보고서 완성", "version": 1}'
    with monkeypatch.context() as older:
        older.setattr(conversation_goal_worker, "GOAL_CONTINUE", reserved)
        await _tell_goal(chat, "보고서 완성", 0)
        await chat.ask(SALES)
        await _goal_given_up()
    await chat.ask(COST)

    assert not misfit_thinking(chat.requests)
    asked = [texts(request) for request in chat.requests]
    assert all(after[: len(before)] == before for before, after in pairwise(asked))
    assert asked[-1].count(reserved) >= 1


@pytest.mark.parametrize("protection", [None, "redact"])
async def test_another_chat_that_reads_this_one_gets_what_was_said_and_nothing_else(
    chat: ClaudeChat,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    protection: DetectionAction | None,
) -> None:
    monkeypatch.setattr("app.conversation_reference.tools.async_session", TestSession)
    thought = {**THINKING, "thinking": "old-private-thought"}
    look_up = tool_use("current_datetime", {}, "toolu_first")
    chat.wire.script = [
        [thought, text("찾아보겠습니다."), look_up],
        [thought, text("천 원 단위입니다.")],
        [thought, {**look_up, "id": "toolu_again"}],
        [thought, text("백만 원 단위입니다.")],
        [text("인건비부터 적습니다.")],
    ]
    await chat.ask(SALES)
    await chat.regenerate(SALES)
    await chat.ask(COST)
    assert _notes(chat.requests[2]) and _recalls(chat.requests[2])
    if protection:
        await chat.protect(protection)

    other = await _conversation(db, await db.get_one(Agent, chat.agent_id), "새 대화")
    await db.commit()
    reads = tool_use("read_conversation", {"conversation_id": str(chat.id)}, "toolu_reads")
    chat.wire.script = [[reads], [text("읽었습니다.")]]
    assert (await replace(chat, id=other.id).ask("지난 대화를 읽어 줘")).status == "completed"

    [[result]] = [
        block["content"]
        for message in chat.requests[-1]["messages"]
        for block in message["content"]
        if isinstance(block, dict) and block["type"] == "tool_result"
    ]
    lines = result["text"].splitlines()
    assert lines[lines.index(f"user: {SALES}") :] == [
        f"user: {SALES}",
        "assistant: 백만 원 단위입니다.",
        f"user: {COST}",
        "assistant: 인건비부터 적습니다.",
        "</past_conversation>",
    ]
    for private in ("old-private-thought", "thought-", "recalled_memories", "재생성"):
        assert private not in result["text"]


async def test_only_the_model_reads_them(chat: ClaudeChat) -> None:
    """Share links, exports, summaries and other chats read what is stored or returned here."""
    await chat.ask(SALES)
    await chat.ask(COST)
    await chat.regenerate(COST)
    sent = str(chat.requests[-1])
    unseen = ("<recalled_memories", "## 재생성 요청")
    assert all(text in sent for text in unseen) and THINKING_PREFIX not in sent
    saved = str(await chat.stored())
    assert THINKING_PREFIX in saved and not any(text in saved for text in unseen)

    path = f"/api/conversations/{chat.id}"
    link = await chat.client.post(f"{path}/share")
    assert link.is_success, link.text
    shared = f"/api/shares/{link.json()['share_token']}/messages"
    shown = [await chat.client.get(url) for url in (f"{path}/ag-ui/snapshot", shared)]
    assert all(answer.is_success and "답변 5" in answer.text for answer in shown)
    async with TestSession() as db:
        rows = {
            table.name: str([*map(tuple, await db.execute(table.select()))])
            for table in Base.metadata.sorted_tables
        }
    assert "답변 5" in rows["message_event_chunks"] and MEMORIES[COST] in rows["memory_records"]
    for hidden in (*unseen, THINKING_PREFIX):
        assert not any(hidden in answer.text for answer in shown)
        assert [name for name, row in rows.items() if hidden in row] == []
