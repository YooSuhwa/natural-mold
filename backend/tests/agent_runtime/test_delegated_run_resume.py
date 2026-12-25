"""A delegated agent works in an edited chat, and its tool approval can be answered."""

from collections.abc import Awaitable, Callable
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolCall, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command, interrupt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.delegated_child_control import ChildTaskLifecycle, DelegatedTaskDispatch
from app.agent_runtime.recovery_checkpoint_saver import RecoveryCheckpointSaver
from app.agent_runtime.runtime_component_builder import build_agent
from app.authz.conversation_run_scope import RunConversationTarget, RunExecutionTarget
from app.chat_recovery.fence import (
    RunFence,
    RunOwnershipLost,
    claim_run_owner,
    fence_for_run,
    run_fence_scope,
)
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Attempt, Effect
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_transitions import _transition_to_running
from app.services.execution_contract.effects import mark_uncertain
from tests.authz import prepared_adapter_testkit as adapter
from tests.authz.runtime_prototype import ScriptedModel
from tests.sqlite_test_engine import TestSession

ROLE = "researcher"
BUILT_IN = "general-purpose"


def call(name: str, call_id: str, **args: str) -> AIMessage:
    return AIMessage(
        id=f"ask-{call_id}",
        content="",
        tool_calls=[ToolCall(name=name, args=args, id=call_id, type="tool_call")],
    )


class DelegatedChat:
    """One chat whose agent hands a report to another agent. Only the models are scripted."""

    def __init__(self, db: AsyncSession, seeded: adapter.Seeded, role: str = ROLE) -> None:
        self.db, self.seeded, self.role = db, seeded, role
        self.saver = InMemorySaver()
        self.sent: list[str] = []
        self.after_sending: Callable[[], Awaitable[None]] | None = None
        self.root = ScriptedModel(
            responses=[
                call("task", "delegate", description="Send the report", subagent_type=role),
                AIMessage(id="root-done", content="All done"),
            ]
        )
        self.child = ScriptedModel(
            responses=[
                call("send_report", "send-1", text="first"),
                call("send_report", "send-2", text="second"),
                AIMessage(id="child-done", content="Reported"),
            ]
        )

    @property
    def conversation_id(self) -> UUID:
        return self.seeded.request.conversation_id

    def config(self, fence: RunFence, checkpoint_id: str | None = None) -> RunnableConfig:
        at = {"checkpoint_id": checkpoint_id} if checkpoint_id else {}
        return {
            "configurable": {
                "thread_id": str(self.conversation_id),
                "moldy_run_id": str(fence.run_id),
                "moldy_tenant_id": str(fence.tenant.tenant_id),
                "checkpoint_ns": "",
                **at,
            }
        }

    async def start(self, run_id: UUID, worker: str = "worker") -> RunFence:
        run, ok = await _transition_to_running(
            RunExecutionTarget(
                run_id,
                RunConversationTarget(
                    self.conversation_id, self.seeded.graph.agent_id, self.seeded.graph.context
                ),
            ),
            worker_instance_id=worker,
        )
        assert run and ok
        return fence_for_run(run)

    async def invoke(
        self, fence: RunFence, value: Any, checkpoint_id: str | None = None
    ) -> dict[str, Any]:
        @tool
        async def send_report(text: str) -> str:
            """Send a report."""
            self.sent.append(text)
            if self.after_sending:
                await self.after_sending()
            return "sent"

        lifecycle = ChildTaskLifecycle(
            fence.tenant, self.conversation_id, self.seeded.child_agent_id, self.role, TestSession
        )
        tracked = self.role != BUILT_IN
        with run_fence_scope(fence):
            graph = build_agent(
                self.root,
                [],
                "Delegate the report.",
                middleware=[DelegatedTaskDispatch({self.role: lifecycle} if tracked else {})],
                checkpointer=RecoveryCheckpointSaver(self.saver, fence),
                subagents=[
                    {
                        "name": self.role,
                        "description": "Sends reports",
                        "system_prompt": "Send it.",
                        "model": self.child,
                        "tools": [send_report],
                        "interrupt_on": {
                            "send_report": {"allowed_decisions": ["approve", "reject"]}
                        },
                        "middleware": [lifecycle.middleware()] if tracked else [],
                    }
                ],
            )
            return await graph.ainvoke(value, self.config(fence, checkpoint_id), durability="sync")

    async def pause(self, fence: RunFence, result: dict[str, Any]) -> str:
        [asked] = result["__interrupt__"]
        run = await self.db.get_one(ConversationRun, fence.run_id, populate_existing=True)
        await transition_run(self.db, run, "interrupted", interrupt_id=asked.id)
        await self.db.commit()
        return asked.id

    async def answer(self, paused: RunFence, interrupt_id: str) -> RunFence:
        accepted = await admit_chat_execution(
            self.db,
            OwnedExecutionRequest(
                conversation_id=self.conversation_id,
                root_agent_id=self.seeded.graph.agent_id,
                context=self.seeded.graph.context,
                source="chat",
                run_source="resume",
                parent_run_id=paused.run_id,
                input_preview=None,
                interrupt_id=interrupt_id,
            ),
        )
        await self.db.commit()
        return await self.start(accepted.run_id)


def decided(kind: str) -> Command[Any]:
    return Command(resume={"decisions": [{"type": kind}]})


@pytest.fixture
def instructions(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> bool:
    async def allowed(*_args: Any) -> bool:
        return request.param

    monkeypatch.setattr(
        "app.agent_runtime.delegated_child_control.child_instructions_allowed", allowed
    )
    return request.param


async def delegated_chat(db: AsyncSession, role: str = ROLE) -> DelegatedChat:
    return DelegatedChat(db, await adapter.seed(db, admit_chat=True), role)


@pytest.mark.parametrize("instructions", [True, False], indirect=True, ids=["tracked", "untracked"])
@pytest.mark.parametrize("role", [ROLE, BUILT_IN])
@pytest.mark.parametrize(
    ("answers", "sent"),
    [
        (("approve", "approve"), ["first", "second"]),
        (("reject", "approve"), ["second"]),
        (("reject", "reject"), []),
    ],
)
async def test_each_answer_to_a_delegated_agent_continues_its_work(
    db: AsyncSession, instructions: bool, role: str, answers: tuple[str, ...], sent: list[str]
) -> None:
    chat = await delegated_chat(db, role)
    fence = await chat.start(chat.seeded.run_id)
    result = await chat.invoke(fence, {"messages": [HumanMessage("Report")]})
    for answer in answers:
        fence = await chat.answer(fence, await chat.pause(fence, result))
        result = await chat.invoke(fence, decided(answer))

    assert "__interrupt__" not in result
    assert result["messages"][-1].content == "All done"
    [returned] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert returned.content == "Reported"
    assert chat.sent == sent
    delegation = (await db.scalars(select(Effect).filter_by(call_id="delegate"))).one()
    attempts = await db.scalars(
        select(Attempt.outcome)
        .filter_by(effect_id=delegation.effect_id)
        .order_by(Attempt.attempt_no)
    )
    assert (delegation.state, list(attempts)) == ("completed", ["unknown", "unknown", "completed"])


@pytest.mark.parametrize("role", [ROLE, BUILT_IN])
async def test_a_lost_worker_cannot_repeat_an_answered_delegation(
    db: AsyncSession, role: str
) -> None:
    chat = await delegated_chat(db, role)
    fence = await chat.start(chat.seeded.run_id)
    result = await chat.invoke(fence, {"messages": [HumanMessage("Report")]})
    answered = await chat.answer(fence, await chat.pause(fence, result))
    successor: list[RunFence] = []

    async def lose_the_worker() -> None:
        run = await db.get_one(ConversationRun, answered.run_id, populate_existing=True)
        await mark_uncertain(db, run.id, run.owner_generation)
        successor.append(claim_run_owner(run, "another-worker"))
        await db.commit()

    chat.after_sending = lose_the_worker
    with pytest.raises((RunOwnershipLost, ToolRecoveryBlocked)):
        await chat.invoke(answered, decided("approve"))
    with pytest.raises(ToolRecoveryBlocked, match="recovery_effect_unconfirmed"):
        await chat.invoke(successor[0], None)
    assert chat.sent == ["first"]


@pytest.mark.parametrize("role", [ROLE, BUILT_IN])
async def test_an_answer_does_not_repeat_what_the_delegated_agent_already_sent(
    db: AsyncSession, role: str
) -> None:
    """Only the delegation goes on. A tool that asked after sending has an uncertain result."""

    async def ask() -> None:
        interrupt({"question": "Send the next one?"})

    chat = await delegated_chat(db, role)
    chat.after_sending = ask
    fence = await chat.start(chat.seeded.run_id)
    result = await chat.invoke(fence, {"messages": [HumanMessage("Report")]})
    answered = await chat.answer(fence, await chat.pause(fence, result))
    result = await chat.invoke(answered, decided("approve"))
    assert chat.sent == ["first"]

    again = await chat.answer(answered, await chat.pause(answered, result))
    with pytest.raises(ToolRecoveryBlocked, match="recovery_effect_unconfirmed"):
        await chat.invoke(again, Command(resume="yes"))
    assert chat.sent == ["first"]


async def test_a_delegated_agent_works_after_an_earlier_message_was_edited(
    db: AsyncSession,
) -> None:
    chat = await delegated_chat(db)
    chat.root.responses.insert(0, AIMessage(id="hello", content="Hello"))
    fence = await chat.start(chat.seeded.run_id)
    await chat.invoke(fence, {"messages": [HumanMessage("Hi", id="first")]})
    saved = [row async for row in chat.saver.alist(chat.config(fence))]
    before_first_message = saved[-1].checkpoint["id"]

    result = await chat.invoke(
        fence, {"messages": [HumanMessage("Report", id="edited")]}, before_first_message
    )
    for _ in range(2):
        fence = await chat.answer(fence, await chat.pause(fence, result))
        result = await chat.invoke(fence, decided("approve"))
    assert [m.content for m in result["messages"] if isinstance(m, HumanMessage)] == ["Report"]
    assert result["messages"][-1].content == "All done"
    assert chat.sent == ["first", "second"]


async def test_a_checkpoint_search_stays_within_its_conversation_and_run(db: AsyncSession) -> None:
    chat = await delegated_chat(db)
    fence = await chat.start(chat.seeded.run_id)
    await chat.invoke(fence, {"messages": [HumanMessage("Report")]})
    saver, config = RecoveryCheckpointSaver(chat.saver, fence), chat.config(fence)
    [newest, older] = [row async for row in saver.alist(config, limit=2)]
    bound = newest.checkpoint["id"]

    async def search(where: RunnableConfig, **before: str) -> list[str]:
        cursor: RunnableConfig = {"configurable": {"checkpoint_id": bound, **before}}
        rows = [row async for row in saver.alist(where, before=cursor, limit=1)]
        return [row.checkpoint["id"] for row in rows]

    assert await search(config) == [older.checkpoint["id"]]
    for foreign in ("thread_id", "moldy_run_id", "moldy_tenant_id"):
        with pytest.raises(RunOwnershipLost):
            await search(config, **{foreign: str(uuid4())})
    with pytest.raises(RunOwnershipLost):
        await search({"configurable": {"checkpoint_id": bound}})
