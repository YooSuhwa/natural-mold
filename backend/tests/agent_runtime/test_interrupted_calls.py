"""A turn that follows a call whose answer never came: what the model reads about that call."""

import asyncio
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from langchain_core.messages import AIMessage, BaseMessage, ToolCall, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from pydantic import PrivateAttr
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.agent_runtime.runtime_component_builder import build_agent
from app.agent_runtime.tool_factory import create_builtin_tool
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.agent_runtime.tools.ask_user import ask_user
from app.chat_recovery.fence import RunFence, claim_run_owner, run_fence_scope
from app.chat_recovery.receipts import ToolRecoveryBlocked, call_endings
from app.mcp import sdk
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_child_task import ConversationChildTask
from app.models.conversation_run import ConversationRun, ConversationRunToolReceipt
from app.models.organization import Tenant
from tests.authz import prepared_entry_testkit as ekit
from tests.authz.runtime_prototype import ScriptedModel
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

LOST = "lost-call"
KEPT = "kept-call"
ENDED = "호출은 끝났지만 결과가 남지 않았습니다"
UNANSWERED = "호출의 결과를 받지 못했습니다"


class Reader(ScriptedModel):
    _read: list[list[BaseMessage]] = PrivateAttr(default_factory=list)

    async def _agenerate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        self._read.append(messages)
        return self._generate(messages)


async def _chat(db: AsyncSession) -> Conversation:
    return await db.get_one(Conversation, await seed_conversation_with_agent())


async def _turn(db: AsyncSession, chat: Conversation, resumes: RunFence | None = None) -> RunFence:
    actor = unit_context(TEST_USER_ID)
    ended = "failed" if resumes is None else "interrupted"
    await db.execute(update(ConversationRun).values(status=ended, is_active=False))
    run = ConversationRun(
        conversation_id=chat.id,
        agent_id=chat.agent_id,
        user_id=actor.user_id,
        org_id=actor.org_id,
        tenant_id=actor.tenant_id,
        source="chat" if resumes is None else "resume",
        parent_run_id=resumes and resumes.run_id,
        is_active=True,
        status="running",
    )
    db.add(run)
    await db.flush()
    fence = claim_run_owner(run, "worker")
    await db.commit()
    return fence


def _receipt(fence: RunFence, call_id: str, **state: str | None) -> ConversationRunToolReceipt:
    values = {"effect_kind": "external_write", "status": "started", "outcome": "unknown", **state}
    return ConversationRunToolReceipt(
        tenant_id=fence.tenant.tenant_id,
        org_id=fence.tenant.org_id,
        run_id=fence.run_id,
        tool_call_id=call_id,
        tool_name="deliver",
        arguments_sha256="0" * 64,
        owner_generation=1,
        **values,
    )


def _asks(name: str, **calls: dict[str, Any]) -> AIMessage:
    ids = {"lost": LOST, "kept": KEPT}
    made = [ToolCall(name=name, args=a, id=ids[n], type="tool_call") for n, a in calls.items()]
    return AIMessage("", tool_calls=made)


async def _answer_is_lost_after_the_other_write() -> None:
    receipt = ConversationRunToolReceipt
    async with asyncio.timeout(30):
        while True:
            async with TestSession() as db:
                done = select(receipt.status).where(receipt.tool_call_id == KEPT)
                if await db.scalar(done) == "completed":
                    break
            await asyncio.sleep(0.05)
    raise ConnectionError("answer lost")


@pytest.mark.parametrize("kind", ["write", "read"])
async def test_the_next_turn_learns_that_a_lost_write_may_have_been_processed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    sent: list[str] = []

    async def deliver() -> str:
        """Deliver a notice."""
        sent.append("notice")
        raise ConnectionError("answer lost")

    tool: BaseTool = StructuredTool.from_function(coroutine=deliver)
    if kind == "read":
        clock = create_builtin_tool("builtin:current_datetime")
        assert clock is not None
        tool = clock
        monkeypatch.setattr(type(tool), "ainvoke", _fail)
    chat, saver = await _chat(db), InMemorySaver()
    ask = AIMessage("", tool_calls=[ToolCall(name=tool.name, args={}, id=LOST, type="tool_call")])
    model = Reader(responses=[ask, AIMessage("answered")])
    config: Any = {"configurable": {"thread_id": str(chat.id)}}

    async def turn(text: str) -> dict[str, Any]:
        with run_fence_scope(await _turn(db, chat)):
            graph = build_agent(model, [tool], "Deliver", checkpointer=saver)
            return await graph.ainvoke({"messages": [("user", text)]}, config, durability="sync")

    with pytest.raises(ToolRecoveryBlocked if kind == "write" else ConnectionError):
        await turn("Deliver it")
    out = await turn("Again?")

    [read] = [m for m in model._read[-1] if isinstance(m, ToolMessage)]
    assert (read.tool_call_id, read.status) == (LOST, "error")
    assert (MAY_HAVE_RUN in read.text) is (kind == "write")
    [saved] = [m for m in out["messages"] if isinstance(m, ToolMessage)]
    assert saved.text in read.text
    assert sent == (["notice"] if kind == "write" else [])


async def test_a_leased_chat_learns_that_a_lost_write_may_have_been_processed(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Its graph is built before the worker owns the run."""
    ask = AIMessage("", tool_calls=[ToolCall(name="lookup", args={}, id=LOST, type="tool_call")])
    harness = await ekit.setup(db, tmp_path, monkeypatch, [ask])
    tenant = await db.get_one(Tenant, harness.seeded.graph.context.tenant_id)
    guardrails = {"mode": "open", "tool_risk": {"external_mutation": "allow"}}
    tenant.settings = {**(tenant.settings or {}), "guardrails": guardrails}
    await db.commit()
    monkeypatch.setattr(sdk, "call_tool", _fail)
    cfg = await ekit.entry_cfg(harness)

    async def turn(run_id: UUID, text: str) -> ConversationRun:
        payload = {"messages": [{"role": "user", "content": text}]}
        run = execute_agent_stream_langgraph
        return await ekit.run_through_worker(harness, run_id, cfg, payload, run)

    lost = await turn(harness.seeded.run_id, "Deliver it")
    assert (lost.llm_path, lost.status) == ("lease", "failed")
    assert lost.error_code == "recovery_effect_unconfirmed"
    harness.script([AIMessage("answered")])
    again = await turn(await ekit.queued_run(harness), "Again?")
    assert (again.llm_path, again.status) == ("lease", "completed")
    [read] = [m for m in ekit.SEEN[-1] if isinstance(m, ToolMessage)]
    assert read.tool_call_id == LOST and MAY_HAVE_RUN in read.text


async def _fail(*_args: Any, **_kwargs: Any) -> Any:
    raise ConnectionError("answer lost")


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
@pytest.mark.parametrize("answer", ["delivered", "보내지 못했습니다."])
async def test_the_next_turn_learns_that_a_call_beside_the_lost_one_ended(
    db: AsyncSession, answer: str
) -> None:
    """A tool can tell in words that it failed, so nothing says that the call took effect."""

    async def deliver(to: str) -> str:
        """Deliver a notice."""
        if to == "second":
            await _answer_is_lost_after_the_other_write()
        return answer

    tool = StructuredTool.from_function(coroutine=deliver)
    chat, saver = await _chat(db), InMemorySaver()
    ask = _asks("deliver", kept={"to": "first"}, lost={"to": "second"})
    model = Reader(responses=[ask, AIMessage("answered")])
    config: Any = {"configurable": {"thread_id": str(chat.id)}}

    async def turn(text: str) -> None:
        with run_fence_scope(await _turn(db, chat)):
            graph = build_agent(model, [tool], "Deliver", checkpointer=saver)
            await graph.ainvoke({"messages": [("user", text)]}, config, durability="sync")

    with pytest.raises(ToolRecoveryBlocked):
        await turn("Deliver both")
    await turn("Again?")
    read = {m.tool_call_id: m for m in model._read[-1] if isinstance(m, ToolMessage)}
    assert {m.status for m in read.values()} == {"error"}
    assert ENDED in read[KEPT].text and UNANSWERED in read[LOST].text
    for message in read.values():
        assert "조회였다면 다시 호출해도 됩니다" in message.text and MAY_HAVE_RUN in message.text


@pytest.mark.usefixtures("concurrent_sqlite_sessions")
async def test_a_leased_chat_learns_that_a_call_beside_the_lost_one_ended(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = _asks("lookup", kept={"n": "first"}, lost={"n": "second"})
    harness = await ekit.setup(db, tmp_path, monkeypatch, [ask])
    tenant = await db.get_one(Tenant, harness.seeded.graph.context.tenant_id)
    guardrails = {"mode": "open", "tool_risk": {"external_mutation": "allow"}}
    tenant.settings = {**(tenant.settings or {}), "guardrails": guardrails}
    await db.commit()

    async def answer(_transport: Any, _name: str, arguments: Any, **_: Any) -> sdk.CallResult:
        if arguments["n"] == "second":
            await _answer_is_lost_after_the_other_write()
        return sdk.CallResult([], {"result": "delivered"}, None, False)

    monkeypatch.setattr(sdk, "call_tool", answer)
    cfg = await ekit.entry_cfg(harness)

    async def turn(run_id: UUID, text: str) -> ConversationRun:
        payload = {"messages": [{"role": "user", "content": text}]}
        run = execute_agent_stream_langgraph
        return await ekit.run_through_worker(harness, run_id, cfg, payload, run)

    lost = await turn(harness.seeded.run_id, "Deliver both")
    assert (lost.llm_path, lost.error_code) == ("lease", "recovery_effect_unconfirmed")
    harness.script([AIMessage("answered")])
    again = await turn(await ekit.queued_run(harness), "Again?")
    assert (again.llm_path, again.status) == ("lease", "completed")
    read = {m.tool_call_id: m.text for m in ekit.SEEN[-1] if isinstance(m, ToolMessage)}
    assert ENDED in read[KEPT] and UNANSWERED in read[LOST]
    assert all(MAY_HAVE_RUN in text for text in read.values())


async def test_a_question_nobody_answered_is_not_a_request_that_was_processed(
    db: AsyncSession,
) -> None:
    chat, saver = await _chat(db), InMemorySaver()
    ask = _asks(ask_user.name, lost={"question": "Which one?"})
    model = Reader(responses=[ask, AIMessage("answered")])
    config: Any = {"configurable": {"thread_id": str(chat.id)}}
    for text in ("Pick one", "Never mind"):
        with run_fence_scope(await _turn(db, chat)):
            graph = build_agent(model, [ask_user], "Ask", checkpointer=saver)
            await graph.ainvoke({"messages": [("user", text)]}, config, durability="sync")
    [read] = [m for m in model._read[-1] if isinstance(m, ToolMessage)]
    assert read.tool_call_id == LOST
    assert MAY_HAVE_RUN not in read.text and ENDED not in read.text


async def test_the_receipts_of_this_chat_tell_how_each_call_ended(db: AsyncSession) -> None:
    chat, other = await _chat(db), await _chat(db)
    elsewhere = await _turn(db, other)
    first = await _turn(db, chat)
    second = await _turn(db, chat)
    waited = await _turn(db, chat)
    resumed = await _turn(db, chat, resumes=await _turn(db, chat, resumes=waited))
    only_read = await _turn(db, chat)
    read_on = await _turn(db, chat, resumes=only_read)
    child = await db.get_one(Agent, chat.agent_id)

    def delegated(
        fence: RunFence, call_id: str, now: RunFence | None = None
    ) -> ConversationChildTask:
        return ConversationChildTask(
            run_id=fence.run_id,
            current_run_id=(now or fence).run_id,
            tool_call_id=call_id,
            child_agent_id=child.id,
            role="helper",
            checkpoint_ns="tools:1",
            status="completed",
        )

    db.add_all(
        [
            _receipt(elsewhere, "other-chat"),
            _receipt(first, "write"),
            _receipt(first, "read", effect_kind="read"),
            _receipt(first, "answered", status="completed", outcome="success"),
            _receipt(first, "refused", status="auth_rejected", outcome="refused"),
            _receipt(first, "not-sent", status="completed", outcome="refused"),
            _receipt(first, "failed", status="completed", outcome="tool_error"),
            _receipt(first, "saved-before-outcomes", status="completed", outcome=None),
            _receipt(first, "only-read", status="completed", outcome="success"),
            delegated(first, "only-read"),
            _receipt(second, "sent-by-the-child", status="completed", outcome="success"),
            delegated(second, "sent-something"),
            _receipt(waited, "sent-before-it-waited", status="completed", outcome="success"),
            delegated(waited, "sent-then-waited", resumed),
            _receipt(only_read, "looked-up", effect_kind="read", status="completed"),
            delegated(only_read, "read-then-waited", read_on),
        ]
    )
    await db.commit()
    closed = {"other-chat", "write", "read", "answered", "refused", "not-sent", "failed"}
    closed |= {"only-read", "sent-something", "never-sent", "saved-before-outcomes"}
    closed |= {"sent-then-waited", "read-then-waited"}
    now = await _turn(db, chat)
    company = now.tenant.tenant_id
    assert await call_endings(db, company, now.run_id, closed, asked=closed) == {
        "write": "unconfirmed",
        "answered": "finished",
        "failed": "unconfirmed",
        "saved-before-outcomes": "unconfirmed",
        "sent-something": "unconfirmed",
        "sent-then-waited": "unconfirmed",
    }
    assert await call_endings(db, uuid4(), now.run_id, closed, asked=closed) == {}
