"""Only the current room run can record that its server-side spend guard fired."""

from dataclasses import replace
from uuid import UUID

import pytest
from langchain.agents import create_agent
from langchain_core.language_models.fake_chat_models import FakeMessagesListChatModel
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime import usage_guard
from app.agent_runtime.runtime.usage_guard import UsageLimitGuardMiddleware, with_usage_guard
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.fake import FakeAuthz
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.chat_recovery.fence import RunOwnershipLost, claim_run_owner, run_fence_scope
from app.models.room_work_execution import RoomAssignmentRun
from tests.authz.h06_support import fresh_limits, set_agent_limit, spend
from tests.conftest import TestSession
from tests.rooms.room_execution_fixture import (
    ExecutionRows,
    next_room_attempt,
    seed_room_execution,
    seed_unit_room_execution,
)
from tests.test_executor import _cfg

__all__ = ["fresh_limits"]
pytestmark = pytest.mark.usefixtures("fresh_limits")


@pytest.fixture
async def rows(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> ExecutionRows:
    monkeypatch.setattr(usage_guard, "async_session", TestSession)
    rows = await seed_unit_room_execution(db)
    await set_agent_limit(db, rows.agent.id, "5")
    return rows


async def _room_config(db: AsyncSession, rows: ExecutionRows) -> AgentConfig:
    context = await room_context_for_run(
        db, rows.run.id, actor=rows.actor, authz=AuthzService(FakeAuthz(), mode="legacy")
    )
    return replace(
        _cfg(),
        org_context=context,
        agent_id=str(rows.agent.id),
        user_id=str(rows.actor.user_id),
        thread_id=str(rows.conversation.id),
    )


async def _invoke(cfg: AgentConfig, run_id: UUID, *, answer: AIMessage) -> AIMessage:
    (guard,) = await with_usage_guard([], cfg)
    assert isinstance(guard, UsageLimitGuardMiddleware)
    graph = create_agent(model=FakeMessagesListChatModel(responses=[answer]), middleware=[guard])
    result = await graph.ainvoke(
        {"messages": [HumanMessage(content="Synthetic request")]},
        config={"configurable": {"thread_id": cfg.thread_id, "moldy_run_id": str(run_id)}},
    )
    response = result["messages"][-1]
    assert isinstance(response, AIMessage)
    return response


async def _codes(db: AsyncSession) -> dict[UUID, str | None]:
    rows = await db.execute(select(RoomAssignmentRun.run_id, RoomAssignmentRun.stop_code))
    return dict(rows.tuples().all())


async def test_only_the_spend_guard_marks_its_physical_run(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    cfg = await _room_config(db, rows)
    spoof = AIMessage(
        content=usage_guard.STOP_MESSAGE,
        additional_kwargs={"moldy_stop": {"code": "quota_exceeded", "scope": "agent"}},
    )
    response = await _invoke(cfg, rows.run.id, answer=spoof)
    assert response.additional_kwargs == spoof.additional_kwargs
    assert await _codes(db) == {rows.run.id: None}

    await spend(db, "5", agent_id=rows.agent.id)
    unused = AIMessage(content="never called")
    private = replace(cfg, org_context=rows.actor)
    child = replace(cfg, usage_root_agent_id=str(rows.agent.id))
    for other in (private, child):
        response = await _invoke(other, rows.run.id, answer=unused)
        assert response.content == usage_guard.STOP_MESSAGE
    assert await _codes(db) == {rows.run.id: None}

    sibling = await seed_room_execution(db, actor=rows.actor, agent=rows.agent)
    await db.commit()
    response = await _invoke(cfg, sibling.run.id, answer=unused)
    assert response.content == usage_guard.STOP_MESSAGE
    assert await _codes(db) == {rows.run.id: "quota_exceeded", sibling.run.id: None}


async def test_late_guard_cannot_mark_the_next_attempt_on_the_same_conversation(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    old = await _room_config(db, rows)
    current = await next_room_attempt(db, rows)
    await spend(db, "5", agent_id=rows.agent.id)
    with pytest.raises(RunOwnershipLost):
        await _invoke(old, current.run.id, answer=AIMessage(content="unused"))
    assert await _codes(db) == {rows.run.id: None, current.run.id: None}

    cfg = await _room_config(db, current)
    assert (await _invoke(cfg, current.run.id, answer=AIMessage(content="unused"))).content == (
        usage_guard.STOP_MESSAGE
    )
    assert await _codes(db) == {rows.run.id: None, current.run.id: "quota_exceeded"}


async def test_replaced_worker_cannot_record_a_quota_stop(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    expired = claim_run_owner(rows.run, "previous-worker")
    current = claim_run_owner(rows.run, "current-worker")
    await spend(db, "5", agent_id=rows.agent.id)
    cfg = await _room_config(db, rows)

    for fence in (expired, None):
        with run_fence_scope(fence), pytest.raises(RunOwnershipLost):
            await _invoke(cfg, rows.run.id, answer=AIMessage(content="unused"))
    assert await _codes(db) == {rows.run.id: None}

    with run_fence_scope(current):
        await _invoke(cfg, rows.run.id, answer=AIMessage(content="unused"))
    assert await _codes(db) == {rows.run.id: "quota_exceeded"}
