"""A teammate's message stays in front of the answer it was first sent for."""

from __future__ import annotations

from collections import Counter
from collections.abc import AsyncIterator
from dataclasses import dataclass, field, replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from langchain.agents import create_agent
from langchain.agents.middleware import HumanInTheLoopMiddleware
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.model_provider_builders import create_chat_model
from app.agent_runtime.recovery_read_tool import RecoverySafeReadTool
from app.agent_runtime.recovery_tool_middleware import RecoveryToolMiddleware
from app.agent_runtime.runtime.reliability import EmptyContentRetryMiddleware
from app.agent_runtime.runtime.tool_result_boundary import ToolResultBoundary
from app.chat_recovery.fence import (
    ExecutionPermissionChanged,
    RunFence,
    claim_run_owner,
    run_fence_scope,
)
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.model import Model
from app.models.organization import Organization
from app.models.team import Delivery, Message, Task
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.execution_contract.admission import consume, transition
from app.services.execution_contract.chat import _resume
from app.team import access, live
from app.team.live import History, TeamModelMiddleware, restore_chat_inputs
from app.team.messages import TeamSession, send
from app.team.tools import tools
from app.tenancy.checkpoint_audit import run_configurable
from tests.anthropic_wire import THINKING, direct_claude, text, tool_use
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.claude_chat import ChatWire
from tests.claude_requests import Request, misfit_thinking, rewritten, texts
from tests.execution_contract.test_skill_plans import resume_worker
from tests.test_team_runtime import priced

__all__ = ["priced"]
pytestmark = pytest.mark.usefixtures("enable_team_messaging")

ANSWERING = {"reply_team_message", "request_user_decision"}


@dataclass
class ParentChat:
    """The chat of the agent that teammates ask and report to, answered by Claude's wire."""

    db: AsyncSession
    root: TeamSession
    peers: list[TeamSession]
    wire: ChatWire
    fence: RunFence
    saver: InMemorySaver = field(default_factory=InMemorySaver)
    tools: list[BaseTool] = field(default_factory=lambda: [*tools(child=False)])

    @property
    def requests(self) -> list[Request]:
        return self.wire.requests

    async def tell(self, kind: str, words: str, peer: int = 0) -> Message:
        sent = await send(
            self.db, self.peers[peer], str(uuid4()), kind, words, to=self.root.task_id
        )
        await self.db.commit()
        return sent

    def reply(self, question: Message, words: str = "국내") -> dict[str, Any]:
        args = {"question_id": str(question.id), "text": words}
        return tool_use("reply_team_message", args, f"toolu_{uuid4().hex[:12]}")

    async def run(self, said: Any, *middleware: Any) -> None:
        model = create_chat_model("anthropic", "claude-sonnet-5-5", "sk-ant-fixture", None)
        graph = create_agent(
            model,
            tools=self.tools,
            system_prompt="팀의 결과를 모아 답하세요.",
            middleware=[
                EmptyContentRetryMiddleware(max_retries=1),
                TeamModelMiddleware(),
                RecoveryToolMiddleware(),
                ToolResultBoundary(),
                *middleware,
            ],
            checkpointer=self.saver,
        )
        fence = self.fence
        scope = run_configurable(str(fence.conversation_id), fence.run_id, fence.tenant.tenant_id)
        with run_fence_scope(fence):
            await graph.ainvoke(said, {"configurable": scope}, durability="sync")

    async def ask(self, question: str, *answers: list[dict[str, Any]]) -> None:
        self.wire.script = [[THINKING, *answer] for answer in answers]
        await self.run({"messages": [HumanMessage(question, id=str(uuid4()))]})
        assert not self.wire.script

    async def next_turn(self) -> None:
        """The run ends and the user's next question starts another one with its own request."""
        run = await self.db.get_one(ConversationRun, self.fence.run_id, populate_existing=True)
        await transition_run(self.db, run, "completed")
        await self.db.commit()
        assert run.agent_id
        accepted = await admit_chat_execution(
            self.db,
            OwnedExecutionRequest(
                conversation_id=run.conversation_id,
                root_agent_id=run.agent_id,
                context=self.fence.tenant,
                source="chat",
                input_preview=None,
            ),
        )
        later = await self.db.get_one(ConversationRun, accepted.run_id)
        await transition_run(self.db, later, "running", worker_instance_id="next")
        self.fence = claim_run_owner(later, "next")
        await self.db.commit()

    async def taken_over(self) -> None:
        """Another worker goes on with the run of the one that died."""
        run = await self.db.get_one(ConversationRun, self.fence.run_id, populate_existing=True)
        self.fence = claim_run_owner(run, "another")
        await self.db.commit()

    async def resumed(self) -> None:
        """Another run takes over the one that waits for the user's approval."""
        run = await self.db.get_one(ConversationRun, self.fence.run_id, populate_existing=True)
        root = await self.db.scalar(
            select(Participant).filter_by(run_id=run.id, parent_path_id=None)
        )
        assert root
        run.interrupt_id = "approval"
        later, self.fence = await resume_worker(
            self.db, run, SimpleNamespace(), actor_id=root.participant_id
        )
        later.interrupt_id = run.interrupt_id
        later.recovery_runtime_digest = "b" * 64
        await transition(self.db, run)
        request = await self.db.get_one(ExecutionRequest, root.request_id)
        event = await _resume(self.db, request, run.id, "approval")
        await consume(self.db, request, event, later.id)
        await self.db.commit()


@pytest.fixture
async def chat(
    db: AsyncSession, priced: Any, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[ParentChat]:
    root, *peers = priced
    wire = ChatWire()
    with direct_claude(monkeypatch, wire):
        chat = ParentChat(db, root, peers, wire, root.fence)
        monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: chat.saver)
        yield chat


def _kept(requests: list[Request]) -> None:
    """Each request starts with the one before it, and no thinking lost what it was based on."""
    assert not rewritten(requests)
    assert not misfit_thinking(requests)
    assert all({tool["name"] for tool in one["tools"]} >= ANSWERING for one in requests)


def _times(request: Request, words: str) -> int:
    return sum(said.count(words) for said in texts(request))


def _answers(chat: ParentChat) -> History:
    """The saved answers of the chat, before anything is put in front of them."""
    [saved] = chat.saver.list(None, limit=1)
    said = saved.checkpoint["channel_values"]["messages"]
    return {one.id: [] for one in said if isinstance(one, AIMessage)}


async def test_a_question_stays_where_it_was_asked_after_it_is_answered(chat: ParentChat) -> None:
    question = await chat.tell("question", "대상 지역은?")
    await chat.ask("시장 조사", [chat.reply(question)], [text("조사를 마쳤습니다.")])
    await chat.ask("요약해 줘", [text("요약입니다.")])
    await chat.next_turn()
    await chat.ask("표로 바꿔 줘", [text("표입니다.")])

    assert len(chat.requests) == 4
    _kept(chat.requests)
    assert [_times(one, "대상 지역은?") for one in chat.requests] == [1, 1, 1, 1]
    assert not any(str(question.id) in str(one.get("system")) for one in chat.requests)


async def test_reports_stay_in_the_order_and_place_they_arrived(chat: ParentChat) -> None:
    question = await chat.tell("question", "기간은?")
    await chat.tell("report", "첫째 보고", 1)
    chat.wire.meanwhile = {0: lambda: chat.tell("report", "둘째 보고", 1)}  # type: ignore[dict-item]
    await chat.ask("시장 조사", [chat.reply(question)], [text("조사를 마쳤습니다.")])
    await chat.tell("report", "셋째 보고")
    await chat.ask("요약해 줘", [text("요약입니다.")])
    await chat.ask("표로 바꿔 줘", [text("표입니다.")])

    _kept(chat.requests)
    said = "".join(texts(chat.requests[-1]))
    places = [said.index(words) for words in ("기간은?", "첫째 보고", "둘째 보고", "셋째 보고")]
    assert places == sorted(places)
    assert [_times(chat.requests[-1], f"{at} 보고") for at in ("첫째", "둘째", "셋째")] == [1, 1, 1]
    rows = (await chat.db.scalars(select(Message).where(Message.kind != "reply"))).all()
    assert {row.state for row in rows} == {"consumed"}


async def test_a_message_is_sent_once_when_an_empty_answer_is_asked_for_again(
    chat: ParentChat,
) -> None:
    question = await chat.tell("question", "대상 지역은?")
    await chat.ask("시장 조사", [], [chat.reply(question)], [], [text("조사를 마쳤습니다.")])
    await chat.ask("요약해 줘", [text("요약입니다.")])

    assert len(chat.requests) == 5
    _kept(chat.requests)
    assert [_times(one, "대상 지역은?") for one in chat.requests] == [1] * 5
    assert chat.requests[0]["messages"] == chat.requests[1]["messages"]
    assert chat.requests[2]["messages"] == chat.requests[3]["messages"]


async def test_a_message_stays_when_another_run_continues_after_approval(chat: ParentChat) -> None:
    question = await chat.tell("question", "대상 지역은?")
    approval = HumanInTheLoopMiddleware(interrupt_on={"reply_team_message": True})
    chat.wire.script = [[THINKING, chat.reply(question)], [THINKING, text("조사를 마쳤습니다.")]]
    await chat.run({"messages": [HumanMessage("시장 조사", id="asked")]}, approval)
    assert len(chat.requests) == 1
    await chat.resumed()
    await chat.run(Command(resume={"decisions": [{"type": "approve"}]}), approval)
    await chat.ask("요약해 줘", [text("요약입니다.")])

    assert len(chat.requests) == 3
    _kept(chat.requests)
    assert [_times(one, "대상 지역은?") for one in chat.requests] == [1, 1, 1]


async def test_a_message_is_delivered_and_answered_only_once(chat: ParentChat) -> None:
    question = await chat.tell("question", "대상 지역은?")
    await chat.ask("시장 조사", [chat.reply(question)], [text("조사를 마쳤습니다.")])
    first = await chat.db.get_one(Message, question.id, populate_existing=True)
    read = (first.read_at, first.state, first.model_output_id, first.consuming_run_id)
    assert first.read_at
    await chat.ask("요약해 줘", [chat.reply(question, "해외")], [text("요약입니다.")])
    await chat.next_turn()
    await chat.ask("표로 바꿔 줘", [text("표입니다.")])

    again = await chat.db.get_one(Message, question.id, populate_existing=True)
    assert (again.read_at, again.state, again.model_output_id, again.consuming_run_id) == read
    delivered = await chat.db.scalars(select(Delivery.id).filter_by(message_id=question.id))
    assert len(delivered.all()) == 1
    replies = await chat.db.scalars(select(Message.body).filter_by(kind="reply"))
    assert replies.all() == ["국내"]
    assert "team_unavailable" in str(chat.requests[3]["messages"][-1])
    _kept(chat.requests)


@pytest.mark.parametrize("missing", ["budget", "price"])
async def test_a_message_that_cannot_be_delivered_leaves_the_request_as_it_was(
    chat: ParentChat, monkeypatch: pytest.MonkeyPatch, missing: str
) -> None:
    await chat.tell("report", "첫째 보고")
    await chat.ask("시장 조사", [text("조사를 마쳤습니다.")])
    await chat.tell("report", "둘째 보고")
    if missing == "budget":
        monkeypatch.setattr(settings, "team_messaging_budget", None)
    else:
        await chat.db.execute(update(Model).values(cost_per_input_token=None))
        await chat.db.commit()
    await chat.ask("요약해 줘", [text("요약입니다.")])

    _kept(chat.requests)
    assert [_times(one, "첫째 보고") for one in chat.requests] == [1, 1]
    assert [_times(one, "둘째 보고") for one in chat.requests] == [0, 0]


def _look() -> BaseTool:
    async def look() -> str:
        return "자료"

    return RecoverySafeReadTool.from_function(coroutine=look, name="look", description="자료 보기")


async def test_an_agent_that_lost_its_team_tools_gets_nothing_new(chat: ParentChat) -> None:
    await chat.tell("report", "첫째 보고")
    await chat.ask("시장 조사", [text("조사를 마쳤습니다.")])
    waiting = await chat.tell("report", "둘째 보고")
    chat.tools = [_look()]
    await chat.ask("요약해 줘", [text("요약입니다.")])

    assert [_times(one, "첫째 보고") for one in chat.requests] == [1, 1]
    assert [_times(one, "둘째 보고") for one in chat.requests] == [0, 0]
    await chat.db.refresh(waiting)
    assert waiting.state == "next"


@pytest.mark.parametrize("died", ["with the answer", "before it was saved", "after it was saved"])
async def test_the_chat_goes_on_after_a_worker_died_with_a_message(
    chat: ParentChat, monkeypatch: pytest.MonkeyPatch, died: str
) -> None:
    report = await chat.tell("report", "첫째 보고")
    observe, confirm = live.observe_output, live.confirm_saved

    async def dies(*seen: Any, **more: Any) -> None:
        if died == "before it was saved":
            await observe(*seen, **more)
        raise RuntimeError("the worker died")

    chat.tools.append(_look())
    step = "confirm_saved" if died == "after it was saved" else "observe_output"
    monkeypatch.setattr(live, step, dies)
    with pytest.raises(RuntimeError, match="the worker died"):
        await chat.ask("시장 조사", [tool_use("look", {}, "toolu_look")])
    monkeypatch.setattr(live, "observe_output", observe)
    monkeypatch.setattr(live, "confirm_saved", confirm)
    await chat.taken_over()
    kept = died == "after it was saved"
    chat.wire.script = [[THINKING, text("조사를 마쳤습니다.")]]
    await chat.run(None)
    await chat.next_turn()
    await chat.ask("요약해 줘", [text("요약입니다.")])

    if kept:
        _kept(chat.requests)
    assert not misfit_thinking(chat.requests)
    assert [_times(one, "첫째 보고") for one in chat.requests] == ([1, 1, 1] if kept else [1, 0, 0])
    row = await chat.db.get_one(Message, report.id, populate_existing=True)
    assert row.state == ("consumed" if kept else "review") and bool(row.read_at) is kept


async def test_a_chat_that_read_many_messages_asks_the_database_no_more(chat: ParentChat) -> None:
    async def queries(reports: int) -> Counter[str]:
        for at in range(reports):
            await chat.tell("report", f"보고 {at}", at % 2)
        await chat.ask("받아 줘", [text("받았습니다.")])
        with queue_resource_sql(chat.db) as asked:
            await chat.ask("요약해 줘", [text("요약입니다.")])
        return Counter(asked)

    few = await queries(2)
    many = await queries(10)
    assert many.total() == few.total()
    assert sum(said.count('"report"') for said in texts(chat.requests[-1])) == 12

    await chat.resumed()
    more = await queries(0) - many
    assert sum(said.count('"report"') for said in texts(chat.requests[-1])) == 12
    assert max(more.values()) < 12, "the run that read them is looked up for every message"


async def test_an_earlier_message_that_cannot_be_checked_now_stops_the_request(
    chat: ParentChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    await chat.tell("report", "첫째 보고")
    await chat.ask("시장 조사", [text("조사를 마쳤습니다.")])
    busy = AsyncMock(side_effect=GateRejected(GateReason.DETECTOR_UNAVAILABLE))
    with monkeypatch.context() as checks:
        checks.setattr(access, "inspect_text", busy)
        with pytest.raises(GateRejected):
            await chat.ask("요약해 줘")
    assert len(chat.requests) == 1
    chat.wire.script = [[THINKING, text("요약입니다.")]]
    await chat.run({"messages": [HumanMessage("요약해 줘", id="again")]})

    assert [_times(one, "첫째 보고") for one in chat.requests] == [1, 1]
    _kept(chat.requests)


async def test_each_member_gets_back_only_what_it_read_itself(chat: ParentChat) -> None:
    """The answers of two members may carry the same id."""
    mine = await chat.tell("report", "내가 받은 보고")
    await chat.ask("시장 조사", [text("조사를 마쳤습니다.")])
    sender, helper = chat.peers
    theirs = await send(
        chat.db, sender, "to a peer", "report", "동료가 받은 보고", to=helper.task_id
    )
    await chat.db.refresh(mine)
    for name in (
        "state",
        "read_at",
        "consuming_run_id",
        "consuming_generation",
        "consuming_checkpoint",
        "model_output_id",
        "model_event_id",
    ):
        setattr(theirs, name, getattr(mine, name))
    await chat.db.commit()

    history = _answers(chat)
    await restore_chat_inputs(chat.fence, history)
    assert "내가 받은 보고" in str(history) and "동료가 받은 보고" not in str(history)
    task = await chat.db.get_one(Task, helper.task_id)
    history = _answers(chat)
    await restore_chat_inputs(chat.fence, history, task.delegation_id)
    assert "동료가 받은 보고" in str(history) and "내가 받은 보고" not in str(history)


async def test_nothing_is_sent_once_a_message_may_no_longer_be_read(chat: ParentChat) -> None:
    await chat.tell("report", "비공개 실적")
    await chat.ask("시장 조사", [text("조사를 마쳤습니다.")])
    org = await chat.db.get_one(Organization, chat.fence.tenant.org_id)
    org.settings = {"features": {"agents.team_parent": False, "agents.team_peer": False}}
    await chat.db.commit()

    history = _answers(chat)
    await restore_chat_inputs(chat.fence, history)
    assert not any(history.values())
    with pytest.raises(ExecutionPermissionChanged):
        await chat.ask("요약해 줘")
    assert len(chat.requests) == 1


async def test_only_the_chat_that_read_a_message_gets_it_back(chat: ParentChat) -> None:
    await chat.tell("report", "첫째 보고")
    await chat.ask("시장 조사", [text("조사를 마쳤습니다.")])
    history = _answers(chat)
    await restore_chat_inputs(chat.fence, history)
    assert "첫째 보고" in str(history)

    mine = chat.fence.tenant
    others = [
        replace(chat.fence, conversation_id=uuid4()),
        *(
            replace(chat.fence, tenant=replace(mine, **{key: uuid4()}))
            for key in ("user_id", "org_id", "tenant_id")
        ),
    ]
    for other in others:
        history = _answers(chat)
        await restore_chat_inputs(other, history)
        assert not any(history.values())
    unrelated: History = {"another-answer": []}
    await restore_chat_inputs(chat.fence, unrelated)
    assert unrelated == {"another-answer": []}
