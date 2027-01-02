"""What a main chat sends to the model, from the first question to a delivered result.

The provider is a fake server, and every run goes through the public command and the real
graph: on the ordinary path, on the prepared one, and with a saved key of the model.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable, Coroutine, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, contextmanager, nullcontext
from dataclasses import dataclass, field, replace
from datetime import timedelta
from functools import partial
from itertools import pairwise
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import httpx2
import pytest
from deepagents.graph import DeepAgentState
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer, moldy_refused_calls, prepared_run_tool_inputs
from app.agent_runtime.credential_resolution import resolve_llm_api_key_for_agent
from app.agent_runtime.memory_event_projection import MEMORY_TOOL_NAMES
from app.agent_runtime.prepared_run_registry import LEASE_MISSING, PreparedRunRegistry
from app.agent_runtime.runtime.repeated_steps import _REFUSED_NOTICE, STOP_AT
from app.agent_runtime.runtime_policy import (
    ReferencePolicyV1,
    RuntimePolicyV1,
    runtime_policy_to_json,
)
from app.agent_runtime.write_failure import NOT_STARTED_NOTICE
from app.async_tasks import results
from app.config import settings
from app.credentials.creation import CredentialCreation
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.independent_chat_job import IndependentChatJob
from app.models.memory import AgentMemorySettings
from app.models.model import Model
from app.schemas.conversation_gate import ConversationGateConfig
from app.services import conversation_run_prepared_denied_recovery as denied_recovery
from app.services import conversation_run_queue_worker as queue_worker
from app.services import conversation_run_worker
from app.services import conversation_stream_service as stream_service
from app.services.ag_ui_fork_checkpoints import _load_checkpoint_messages
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_prepared_recovery import terminalize_orphaned_prepared_runs
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_queue_launch import launch_claimed_input_here
from app.services.conversation_run_recovery import recover_stale_chat_runs
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_task_registry import RunTaskRegistry
from app.tenancy.checkpoint_audit import run_configurable
from tests.anthropic_wire import AnthropicWire, direct_claude, text, tool_use
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import (
    TEST_TENANT_ID,
    create_test_credential,
    unit_context,
)
from tests.claude_requests import rewritten, spoken, texts
from tests.conftest import TEST_USER_ID, TestSession, make_model, override_get_current_user
from tests.feature_setting_helpers import company_allows_independent_work
from tests.login_fixture import fixture_access
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_conversation_gate_web_input_shapes import _publish_policy
from tests.test_conversations_router import completed_local_run as completed_local_run
from tests.test_moldy_handover import follow
from tests.test_moldy_self_task import WORK
from tests.test_moldy_sessions import HOME, SESSIONS
from tests.test_moldy_sessions import configured as configured
from tests.test_moldy_sessions import request as session

CTX = unit_context(TEST_USER_ID)


type Blocks = Sequence[dict[str, Any]]
SAID = [text("확인했습니다.")]
ALONE = runtime_policy_to_json(
    RuntimePolicyV1(version=1, reference=ReferencePolicyV1(past_conversations=False))
)


class Claude(AnthropicWire):
    """Refuses a chat that is longer than ``limit`` letters, whatever limit the app has saved."""

    limit = 10**9
    refusals = 0

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        if len(json.dumps(json.loads(request.content)["messages"])) <= self.limit:
            return super().__call__(request)
        self.refusals += 1
        error = {"type": "invalid_request_error", "message": "prompt is too long: 9 tokens"}
        return httpx2.Response(400, json={"type": "error", "error": error})


@dataclass
class Talk:
    """The main chat of a person, answered by scripted blocks."""

    client: Any
    chat: UUID
    address: dict[str, Any]
    saver: InMemorySaver
    path: str
    wire: Claude = field(default_factory=Claude)
    ends: tuple[str, ...] = ("completed", "interrupted")

    async def main(self) -> dict[str, Any]:
        home = (await self.client.get(HOME)).json()
        names = ("main_conversation_id", "main_generation", "context_revision", "checkpoint_id")
        return {name: home.get(name, self.address.get(name)) for name in names}

    async def settled(self) -> ConversationRun:
        """The newest run, once none works. One that ends may still start the next."""
        registry = conversation_run_worker.get_run_task_registry()
        query = select(ConversationRun).where(ConversationRun.conversation_id == self.chat)
        async with asyncio.timeout(30):
            while True:
                async with TestSession() as own:
                    runs = (await own.scalars(query.order_by(ConversationRun.created_at))).all()
                if not any(run.is_active for run in runs) and not registry.active_run_ids():
                    return runs[-1]
                await asyncio.sleep(0.02)

    async def last(self) -> ConversationRun:
        run = await self.settled()
        assert run.status in self.ends, (run.status, run.error_code)
        assert run.llm_path == ("lease" if self.path == "prepared" else "ordinary")
        return run

    async def post(
        self, asked: str | None, *answers: Blocks, moldy: dict[str, Any] | None = None, **more: Any
    ) -> list[dict[str, Any]]:
        """The requests that this turn sent."""
        sent = len(self.wire.requests)
        self.wire.answers += answers or (SAID,)
        messages = [{"id": str(uuid4()), "role": "user", "content": asked}] if asked else []
        props = {"moldy": {"main": await self.main(), **(moldy or {})}}
        body = ag_ui_run_input(self.chat, messages=messages, forwardedProps=props, **more)
        answer = await self.client.post(f"/api/conversations/{self.chat}/ag-ui/runs", json=body)
        assert answer.status_code == 200, answer.text
        await self.last()
        return self.wire.requests[sent:]

    async def reply(self, *decisions: dict[str, Any], answers: Sequence[Blocks] = ()) -> list:
        waiting = [
            stop.id
            async for row in self.saver.alist(self.thread)
            for write in row.pending_writes or []
            if write[1] == "__interrupt__"
            for stop in write[2]
        ]
        answer = {"interruptId": waiting[0], "status": "resolved"}
        return await self.post(
            None, *answers, resume=[{**answer, "payload": {"decisions": [*decisions]}}]
        )

    @property
    def thread(self) -> Any:
        return {"configurable": {"thread_id": str(self.chat), "checkpoint_ns": ""}}

    async def heads(self) -> list[tuple[str, list[Any]]]:
        ids = [row.checkpoint["id"] async for row in self.saver.alist(self.thread)]
        read = _load_checkpoint_messages
        return [(i, await read(self.saver, str(self.chat), TEST_TENANT_ID, i)) for i in ids]

    async def again(self, *answers: Blocks) -> list[dict[str, Any]]:
        heads = await self.heads()
        asked = next(i for i, rows in heads if rows and rows[-1].type == "human")
        turn = {"operation": "regenerate", "checkpointId": asked, "expectedHead": heads[0][0]}
        return await self.post(None, *answers, moldy=turn)

    async def edit(self, words: str, *answers: Blocks) -> list[dict[str, Any]]:
        heads = await self.heads()
        questions = sum(row.type == "human" for row in heads[0][1])
        before = next(
            i
            for i, rows in heads
            if rows
            and rows[-1].type == "ai"
            and not rows[-1].tool_calls
            and sum(row.type == "human" for row in rows) == questions - 1
        )
        turn = {"operation": "edit", "checkpointId": before, "expectedHead": heads[0][0]}
        return await self.post(words, *answers, moldy=turn)

    async def remember(self, numbers: Iterable[int], answer: str) -> None:
        """Turns that the chat had before, as they are stored."""
        builder = StateGraph(DeepAgentState)
        builder.add_node("answer", lambda state: {"messages": [AIMessage(answer, id=str(uuid4()))]})
        builder.add_edge(START, "answer")
        builder.add_edge("answer", END)
        graph = builder.compile(checkpointer=self.saver)
        agent = UUID(self.address["agent_id"])
        for question in (f"요청{number}" for number in numbers):
            asked = OwnedExecutionRequest(self.chat, agent, CTX, "chat", question)
            async with TestSession() as own:
                run_id = (await admit_chat_execution(own, asked)).run_id
                run = await own.get_one(ConversationRun, run_id)
                await transition_run(own, run, "running", worker_instance_id="sent-requests")
                await transition_run(own, run, "completed")
                await own.commit()
            await graph.ainvoke(
                {"messages": [HumanMessage(question, id=str(uuid4()))]},
                {"configurable": run_configurable(str(self.chat), run_id, CTX.tenant_id)},
                durability="sync",
            )

    async def move(self) -> None:
        """The main chat goes on in a new conversation, as after a changed privacy rule."""
        last = (await self.last()).id
        async with TestSession() as own:
            run = await own.get_one(ConversationRun, last)
            run.metadata_json = {**(run.metadata_json or {}), "moldy_context_policy": "old"}
            await own.commit()
        follows = follow({"conversation_id": str(self.chat), "main": await self.main()})
        opened = await self.client.post(SESSIONS, json=follows)
        assert opened.status_code == 200, opened.text
        self.address = {**self.address, **opened.json()}
        self.chat = UUID(self.address["execution_conversation_id"])

    async def give_away(self) -> None:
        """Start a task that works outside of this chat."""
        async with TestSession() as own:
            query = select(ConversationRun).where(ConversationRun.conversation_id == self.chat)
            asked = (await own.scalars(query.order_by(ConversationRun.created_at))).all()[-1]
        work = {
            "request_id": str(uuid4()),
            "conversation_id": str(self.chat),
            "operation": "task.start",
            "typed_args": {"instruction_ref": str(asked.id), "format": "text"},
            "main": await self.main(),
        }
        started = await self.client.post(WORK, json=work)
        assert started.is_success, started.text

    async def taken_over(
        self,
        monkeypatch: pytest.MonkeyPatch,
        turn: Coroutine[Any, Any, Any],
        first: AbstractContextManager[None] | None = None,
        meanwhile: Callable[[], Awaitable[None]] | None = None,
    ) -> ConversationRun:
        """``turn`` loses its ``first`` worker while the model answers, and another goes on."""
        asked, never = asyncio.Event(), asyncio.Event()

        async def silence() -> None:
            asked.set()
            await never.wait()

        with first or nullcontext(), monkeypatch.context() as silent:
            silent.setattr(Claude, "__call__", lambda *_: silence())
            lost = asyncio.create_task(turn)
            async with asyncio.timeout(30):
                await asked.wait()
        if meanwhile:
            await meanwhile()
        other = RunTaskRegistry(worker_instance_id="another-server")
        due = {"session_factory": TestSession, "stale_before": utc_now_naive() + timedelta(hours=1)}
        with monkeypatch.context() as restarted:
            restarted.setattr(conversation_run_worker, "get_run_task_registry", lambda: other)
            restarted.setattr(denied_recovery, "get_prepared_run_registry", PreparedRunRegistry)
            await terminalize_orphaned_prepared_runs(**due)
        await recover_stale_chat_runs(
            **due, registry=other, company_session=lambda _: TestSession()
        )
        await asyncio.gather(*(task for run in other.active_run_ids() if (task := other.get(run))))
        never.set()
        await asyncio.gather(lost, return_exceptions=True)
        return await self.settled()

    async def result(self, *answers: Blocks) -> list[dict[str, Any]]:
        """Deliver the result of a task to this chat, and give one away first if none was."""
        async with TestSession() as own:
            given = await own.scalar(select(IndependentChatJob.id))
        if given is None:
            await self.give_away()
        async with TestSession() as own:
            job = (await own.scalars(select(IndependentChatJob))).one()
            child = await own.get_one(ConversationRun, job.child_run_id)
            await transition_run(own, child, "running", worker_instance_id="sent-requests")
            await transition_run(own, child, "completed")
            await own.commit()
            assert await results.deliver_result(own, job, CTX)
            await own.commit()
            claimed = await claim_next_input(own, conversation_id=self.chat, context=CTX)
            await own.commit()
            assert claimed
            input_id, run_id = claimed.input.id, claimed.run.id
        sent = len(self.wire.requests)
        self.wire.answers += answers or (SAID,)
        await launch_claimed_input_here(input_id, expected_run_id=run_id)
        assert (await self.last()).id == run_id
        return self.wire.requests[sent:]


@pytest.fixture(params=["ordinary", "prepared", "saved key"])
async def talk(
    request: pytest.FixtureRequest,
    client,
    db,
    configured,
    monkeypatch,
    tmp_path,
    detached_reader,
    concurrent_sqlite_sessions,
    completed_local_run,
):
    """With a saved key of the model, another worker can take over every run of the chat."""
    saver = checkpointer._checkpointer
    assert isinstance(saver, InMemorySaver)
    for path in ("agent_runtime.runtime_component_builder", "agent_runtime.runtime_config"):
        monkeypatch.setattr(f"app.{path}._DATA_DIR", tmp_path / "data")
    for path in ("database", "agent_runtime.runtime.usage_guard", "agent_runtime.tools.memory"):
        monkeypatch.setattr(f"app.{path}.async_session", TestSession)
    monkeypatch.setattr(queue_worker, "async_session", TestSession)
    resolve = AsyncMock(return_value="sk-ant-fixture")
    if request.param == "saved key":
        resolve = resolve_llm_api_key_for_agent
    monkeypatch.setattr(stream_service, "resolve_llm_api_key_for_agent", resolve)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", AsyncMock())
    monkeypatch.setattr(results, "task_answer", AsyncMock(return_value="3분기 매출은 481입니다."))
    model = await db.get_one(Model, configured)
    model.provider, model.model_name, model.context_window = "anthropic", "claude-sonnet-5", 10**6
    await db.commit()
    client.cookies.set(settings.cookie_name_access, await fixture_access(TEST_USER_ID))
    opened = await client.post(SESSIONS, json=session())
    assert opened.status_code == 200, opened.text
    address = opened.json()
    agent = await db.get_one(Agent, UUID(address["agent_id"]))
    if request.param == "saved key":
        key = CredentialCreation("anthropic", "Claude", {"api_key": "sk-ant-fixture"})
        agent.llm_credential_id = (await create_test_credential(db, key, CTX)).id
        await db.commit()
    if request.param == "prepared":
        agent.runtime_policy = ALONE
        db.add(AgentMemorySettings(agent_id=agent.id, memory_policy_override="off"))
        await db.commit()
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", False)
    chat = UUID(address["execution_conversation_id"])
    talk = Talk(client, chat, address, saver, request.param)
    with direct_claude(monkeypatch, talk.wire):
        yield talk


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


QUESTION = tool_use("ask_user", {"question": "어느 분기인가요?", "options": ["3분기", "4분기"]})
DRAFT_CALL = tool_use("moldy_save_private_draft", {"text": "원문"})
PROPOSAL_CALL = tool_use("moldy_propose_work", {"kind": "self"}, "toolu_02Pr")
CHILD_CALL = tool_use(
    "task",
    {"description": "인사말 쓰기", "subagent_type": "general-purpose"},
    "toolu_02Ch",
)


def shared(body: dict[str, Any]) -> str:
    """What every request of the chat starts with, to the letter."""
    return json.dumps([body["tools"], body["system"]], ensure_ascii=False)


def told(body: dict[str, Any]) -> str:
    """The results of the last calls, as the model reads them."""
    blocks = body["messages"][-1]["content"]
    assert {block["type"] for block in blocks} == {"tool_result"}
    return str([block["content"] for block in blocks])


async def protect(db: AsyncSession, found: str) -> None:
    policy = {"web_mode": "enforce", "on_detection": found}
    await _publish_policy(db, ConversationGateConfig.model_validate(policy))
    await db.commit()


async def test_every_run_sends_the_same_tools_and_instructions(talk):
    (first,) = await talk.post("안녕하세요")
    stopped = await talk.post("매출은 얼마인가요?", [QUESTION])
    resumed = await talk.reply({"type": "respond", "message": "4분기"})
    asked = await talk.post("고마워요")
    notice = await talk.result()
    later = await talk.post("이어서 정리해 주세요")
    again = await talk.again()
    edited = await talk.edit("표로 정리해 주세요")
    for sent in (stopped, resumed, asked, notice, later, again, edited):
        assert [shared(body) for body in sent] == [shared(first)]


@pytest.mark.parametrize(
    "call",
    [
        tool_use("moldy_platform_read", {"kind": "usage"}),
        tool_use("current_datetime", {}),
        tool_use("task", {"description": "조사", "subagent_type": "general-purpose"}),
        QUESTION,
        DRAFT_CALL,
    ],
    ids=lambda call: call["name"],
)
async def test_a_delivered_result_is_answered_without_a_card_or_a_tool(talk, call):
    await talk.post("3분기 매출을 조사해 주세요")
    _, after = await talk.result([call], [text("3분기 매출은 481입니다.")])
    assert "작업 결과를 알리는 차례라 도구 사용이 막혀 있습니다" in told(after)
    run, messages = await talk.last(), (await talk.heads())[0][1]
    assert run.status == "completed"
    assert messages[-1].text == "3분기 매출은 481입니다."


@pytest.mark.parametrize("found", [None, "redact", "block"])
async def test_a_result_that_only_calls_refused_tools_stops_at_the_limit(talk, db, found):
    if found:
        await protect(db, found)
    await talk.post("3분기 매출을 조사해 주세요")
    talk.ends = ("failed",)
    names = ("moldy_platform_read", "current_datetime", "task")
    calls = [[tool_use(names[n % 3], {"query": str(n)}, f"toolu_{n}")] for n in range(40)]
    sent = await talk.result(*calls)
    assert len(sent) == STOP_AT and (await talk.last()).error_code == "repeated_steps"
    assert texts(sent[-1])[-1] == _REFUSED_NOTICE
    assert sent[-1]["tools"] == sent[0]["tools"]
    assert sent[-1].get("tool_choice") == sent[0].get("tool_choice")


@pytest.mark.parametrize("turn", ["again", "edit"])
async def test_a_branch_answers_on_when_it_cannot_save_a_draft(talk, turn):
    await talk.post("안녕하세요")
    await talk.post("감사 인사를 써 주세요")
    calls, answer = [DRAFT_CALL], [text("저장은 새 질문으로 요청해 주세요.")]
    sent = await (
        talk.again(calls, answer) if turn == "again" else talk.edit("저장", calls, answer)
    )
    assert "NEW_QUESTION_REQUIRED" in told(sent[-1])
    assert (await talk.last()).status == "completed"
    assert (await talk.heads())[0][1][-1].text == "저장은 새 질문으로 요청해 주세요."


SECRET = "비공개 메모"
PRIVATE = {*MEMORY_TOOL_NAMES, "read_file", "write_file", "edit_file"}


@pytest.mark.parametrize("turn", ["again", "result"])
@pytest.mark.parametrize("found", [None, "redact"])
async def test_a_refused_call_is_shown_as_not_started(talk, db, monkeypatch, found, turn):
    """While the answer streams, and when the chat is opened again."""
    if found:
        await protect(db, found)
    reader = replace(await override_get_current_user(), is_super_user=CTX.is_super_user)
    actor = "app.services.ag_ui_read_access.authenticated_actor"
    monkeypatch.setattr(actor, AsyncMock(return_value=reader))
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    (first,) = await talk.post("안녕하세요")
    calls = [PROPOSAL_CALL, DRAFT_CALL]
    if turn == "result":
        names = [tool["name"] for tool in first["tools"] if tool["name"] in PRIVATE]
        assert {"read_file", "write_file", "edit_file"} <= {*names}
        assert talk.path == "prepared" or MEMORY_TOOL_NAMES & {*names}
        calls = [
            tool_use(name, {"content": SECRET} if "memory" in name else {"file_path": "/a"}, name)
            for name in names
        ]
    await (talk.result if turn == "result" else talk.again)(calls, SAID)
    chat, run = f"/api/conversations/{talk.chat}/ag-ui", await talk.last()
    query = {"physicalRunId": str(run.id), "limit": 256}
    frames = (await talk.client.get(f"{chat}/events", params=query)).json()["frames"]
    streamed = [frame["event"] for frame in frames if frame["event"]["type"] == "TOOL_CALL_RESULT"]
    opened = (await talk.client.get(f"{chat}/snapshot", params={"display": "true"})).json()
    for rows in (streamed, [row for row in opened["messages"] if row["role"] == "tool"]):
        assert [row["content"] for row in rows] == [NOT_STARTED_NOTICE] * len(calls)
        assert {row["metadata"]["moldy"]["writeFailure"] for row in rows} == {"not_started"}
    assert SECRET not in json.dumps([frames, opened], ensure_ascii=False)


async def test_a_new_question_asks_before_it_saves_a_draft(talk):
    assert len(await talk.post("초안으로 저장해 주세요", [DRAFT_CALL])) == 1
    assert (await talk.last()).status == "interrupted"


@pytest.mark.parametrize("found", [None, "redact", "block"])
async def test_a_subagent_of_a_branch_is_refused_a_draft_without_a_card(talk, db, found):
    if found:
        await protect(db, found)
    _, before, _ = await talk.post("감사 인사를 써 주세요", [CHILD_CALL], SAID, SAID)
    _, child, refused, _ = await talk.again([CHILD_CALL], [DRAFT_CALL], SAID, SAID)
    assert child["tools"] == before["tools"]
    held = moldy_refused_calls
    reason = held.NO_CHILD_DRAFT if talk.path == "prepared" else held.NO_DRAFT
    assert reason in told(refused)
    assert (await talk.last()).status == "completed"


async def test_a_subagent_compiled_ahead_never_asks_to_save_a_draft(talk):
    sent = await talk.post("초안으로 저장해 주세요", [CHILD_CALL], [DRAFT_CALL], SAID, SAID)
    if talk.path == "prepared":
        assert moldy_refused_calls.NO_CHILD_DRAFT in told(sent[2])
        assert (await talk.last()).status == "completed"
        return
    assert (await talk.last()).status == "interrupted"
    saved, _ = await talk.reply({"type": "approve"})
    assert '"saved":true' in told(saved)


async def test_a_shortened_chat_starts_the_same_before_and_after_a_result(talk, db, configured):
    model = await db.get_one(Model, configured)
    model.context_window = 200_000
    await db.commit()
    for number in range(9):
        await talk.post(f"{number}번째 질문", [text("답변 " * (8000 if number < 5 else 1))])
    (before,) = await talk.post("이어서 정리해 주세요")
    (delivered,) = await talk.result()
    (after,) = await talk.post("고마워요")
    start, *_ = before["messages"]
    assert "주제 발췌입니다" in str(start)
    assert delivered["messages"][0] == after["messages"][0] == start


@pytest.mark.parametrize("kind", ["history", "decisions"])
async def test_a_chat_reads_what_was_said_before_and_in_the_chat_it_continues(talk, kind):
    await talk.post("결정: 봄마당 배송 = 문 앞")
    call = tool_use("moldy_platform_read", {"kind": kind, "query": "봄마당"})
    for moved in (False, True):
        if moved:
            await talk.move()
        _, read = await talk.post("전에 어떻게 정했나요?", [call], SAID)
        assert "봄마당 배송 = 문 앞" in told(read)


async def ask_ninety_times(talk: Talk, db: AsyncSession, model_id: UUID) -> None:
    """The start of the chat moves only when the excerpt that replaces it covers more."""
    model = await db.get_one(Model, model_id)
    model.context_window = 200_000
    await db.commit()
    await talk.post("요청0")
    await talk.remember(range(1, 86), "답변" * 700)
    sent = []
    for number in range(86, 90):
        call = tool_use("current_datetime", {}, f"toolu_{number}")
        sent += await talk.post(f"요청{number}", [call], [text("답변" * 2000)])
    starts = [spoken(body)[0][1] for body in sent]
    assert all("주제 발췌입니다" in start for start in starts)
    cuts = {n for n, (before, after) in enumerate(pairwise(starts), 1) if before != after}
    assert set(rewritten(sent)) == cuts and 0 < len(cuts) < 3
    assert texts(sent[-1])[-3:] == ["요청87", "요청88", "요청89"]


async def test_a_chat_of_ninety_turns_goes_to_the_end(talk, db, configured):
    await ask_ninety_times(talk, db, configured)


@pytest.mark.parametrize("found", [None, "redact", "block"])
async def test_a_chat_goes_on_when_the_model_takes_less_than_its_saved_limit(talk, db, found):
    if found:
        await protect(db, found)
    for number in range(3):
        await talk.post(f"{number}번째 질문", [text("답변 " * 5000)])
    talk.wire.limit = 20_000
    read, sent = await talk.post(
        "이어서 정리해 주세요", [tool_use("current_datetime", {})], [text("정리했습니다.")]
    )
    assert talk.wire.refusals == 1
    for body in (read, sent):
        topics, question, *_ = body["messages"]
        assert "주제 발췌입니다" in str(topics) and "2번째 질문" in str(topics)
        assert "이어서 정리해 주세요" in str(question)
    assert [m.text for m in (await talk.heads())[0][1]][-1] == "정리했습니다."
    await talk.post("고마워요")
    assert talk.wire.refusals == 2


@contextmanager
def before_the_same_tools(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """An answer used to get only the tools that it could use."""
    tools = prepared_run_tool_inputs.append_main_tools
    with monkeypatch.context() as patched:
        fewer = partial(tools, main_proposals=False, main_draft=True)
        patched.setattr(
            prepared_run_tool_inputs,
            "append_main_tools",
            lambda *given, **_: fewer(*given),
        )
        yield


@pytest.mark.parametrize(
    ("call", "decision"),
    [(QUESTION, {"type": "respond", "message": "4분기"}), (DRAFT_CALL, {"type": "approve"})],
    ids=["question", "approval"],
)
async def test_a_run_that_waited_with_fewer_tools_goes_on(talk, monkeypatch, call, decision):
    with before_the_same_tools(monkeypatch):
        (waited,) = await talk.post("매출을 정리해 주세요", [call])
    assert (await talk.last()).status == "interrupted"
    resumed = await talk.reply(decision, answers=[[text("정리했습니다.")]])
    assert (await talk.last()).status == "completed"
    (later,) = await talk.post("고마워요", SAID)
    assert waited["tools"] != later["tools"]
    assert all(body["tools"] == later["tools"] for body in resumed)


@pytest.mark.parametrize("contract", ["enforce", "off"])
async def test_a_model_changed_while_a_question_is_answered(
    talk, db, monkeypatch, meanwhile, contract
):
    """The run stops, and does not go on with a model that the person left."""
    monkeypatch.setattr(settings, "execution_contract_mode", contract)
    other = (await make_model(db, provider="anthropic", model_name="claude-haiku-5")).id
    await db.commit()

    async def choose() -> None:
        async with TestSession() as own:
            await own.execute(update(Agent).values(model_id=other))
            await own.commit()

    meanwhile[0] = choose
    talk.ends = ("failed",)
    sent = await talk.post("오늘 날짜를 알려 주세요", [tool_use("current_datetime", {})], SAID)
    assert len(sent) == 1


@pytest.mark.parametrize("talk", ["prepared", "saved key"], indirect=True)
async def test_an_answer_cut_off_with_fewer_tools_stops_and_can_be_asked_again(talk, monkeypatch):
    await talk.post("안녕하세요")
    turn, first = talk.post("이어서 정리해 주세요"), before_the_same_tools(monkeypatch)
    run = await talk.taken_over(monkeypatch, turn, first)
    stopped = LEASE_MISSING if talk.path == "prepared" else "recovery_policy_changed"
    assert (run.status, run.error_code) == ("failed", stopped)
    assert len(talk.wire.requests) == 1
    await talk.again()
    assert (await talk.last()).status == "completed"


@pytest.mark.parametrize("found", ["redact", "block"])
async def test_the_reasons_for_a_refusal_pass_the_privacy_checks(talk, db, found):
    await protect(db, found)
    await talk.post("3분기 매출을 조사해 주세요")
    _, after = await talk.result([DRAFT_CALL], SAID)
    assert moldy_refused_calls.RESULT_TURN in told(after)
    _, saved = await talk.again([DRAFT_CALL], SAID)
    assert moldy_refused_calls.NO_DRAFT in told(saved)
    _, proposed = await talk.again([tool_use("moldy_propose_work", {"kind": "self"})], SAID)
    assert moldy_refused_calls.NO_PROPOSAL in told(proposed)
    assert (await talk.last()).status == "completed"


@pytest.mark.parametrize("talk", ["prepared"], indirect=True)
async def test_a_result_that_stopped_before_calls_were_refused_goes_on(talk, monkeypatch):
    """Only a prepared run could stop: an ordinary one was sent no tools for a result."""
    await talk.post("3분기 매출을 조사해 주세요")
    with monkeypatch.context() as before:
        before.setattr(moldy_refused_calls, "refused", AsyncMock(return_value=None))
        assert len(await talk.result([QUESTION])) == 1
    assert (await talk.last()).status == "interrupted"
    call = tool_use("current_datetime", {}, "toolu_02Bb")
    answer = {"type": "respond", "message": "4분기"}
    read, refused = await talk.reply(answer, answers=[[call], SAID])
    assert "4분기" in told(read)
    assert "작업 결과를 알리는 차례라 도구 사용이 막혀 있습니다" in told(refused)
    assert (await talk.last()).status == "completed"
