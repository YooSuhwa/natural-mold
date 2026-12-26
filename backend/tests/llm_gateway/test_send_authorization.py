"""A send follows the run and agent attached to the recorded attempt."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm_authz import decision
from app.llm_authz.contract import Refusal, Refused
from app.llm_authz.tokens import Grant
from app.llm_gateway.contracts import CallSpec, LogicalCall, Route, RouteCall
from app.llm_gateway.ledger import PostgresLedger
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.emergency_stop import EmergencyStop
from app.models.execution_contract import Attempt
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession, make_user


@pytest.fixture
async def running(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> CallSpec:
    async def simulated_provider(*_args: object) -> str:
        return "ok"

    monkeypatch.setattr(decision, "_key", simulated_provider)
    chat = await seed_conversation(db)
    run = ConversationRun(
        conversation_id=chat.id,
        agent_id=chat.agent_id,
        user_id=TEST_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        source="chat",
        status="running",
        is_active=True,
    )
    db.add(run)
    await db.commit()
    return CallSpec("chat", TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, chat.agent_id, run.id)


async def _attempt(spec: CallSpec) -> Grant:
    route = Route("openai", "gpt-4o-mini", "", transport="agentgateway")
    call = RouteCall(LogicalCall(), spec, route, 5, 5, sends=1)
    ticket = await PostgresLedger(TestSession, limits="off").open(call)
    return Grant(ticket.attempt_id, spec.tenant_id, spec.org_id, "openai", "gpt-4o-mini", None)


async def _refused(grant: Grant) -> None:
    with pytest.raises(Refused) as error:
        await decision.open_key(grant, maker=TestSession)
    assert error.value.reason == Refusal.RUN_ENDED
    async with TestSession() as db:
        attempt = await db.get_one(Attempt, grant.attempt_id)
        assert attempt.token_used_at is None


@pytest.mark.parametrize("scope", ["agent", "user"])
@pytest.mark.parametrize("purpose", ["chat", "followup"])
async def test_stop_and_release_between_record_and_dispatch(
    db: AsyncSession, running: CallSpec, scope: str, purpose: str
) -> None:
    spec = running if purpose == "chat" else replace(running, purpose=purpose, run_id=None)
    agent = await db.get_one(Agent, spec.agent_id)
    owner = await make_user(db)
    agent.user_id = owner.id
    await db.commit()
    grant = await _attempt(spec)
    stop = EmergencyStop(
        tenant_id=spec.tenant_id,
        scope_type=scope,
        scope_id=agent.id if scope == "agent" else owner.id,
        reason="점검",
        stopped_at=datetime.now(UTC),
    )
    db.add(stop)
    await db.commit()
    await _refused(grant)

    stop.status = "released"
    await db.commit()
    assert await decision.open_key(grant, maker=TestSession) == "ok"


async def test_stopping_one_agent_keeps_others_available(
    db: AsyncSession, running: CallSpec
) -> None:
    grant = await _attempt(running)
    other = await seed_conversation(db)
    db.add(
        EmergencyStop(
            tenant_id=running.tenant_id,
            scope_type="agent",
            scope_id=other.agent_id,
            reason="점검",
            stopped_at=datetime.now(UTC),
        )
    )
    await db.commit()
    assert await decision.open_key(grant, maker=TestSession) == "ok"


async def test_a_run_needs_a_recorded_actor(running: CallSpec) -> None:
    grant = await _attempt(replace(running, agent_id=None))
    await _refused(grant)


@pytest.mark.parametrize("change", ["archived", "detached", "owner_changed", "changed_agent"])
async def test_recheck_the_participant_against_the_live_run(
    db: AsyncSession, running: CallSpec, change: str
) -> None:
    grant = await _attempt(running)
    run = await db.get_one(ConversationRun, running.run_id)
    if change == "archived":
        agent = await db.get_one(Agent, running.agent_id)
        agent.archived_at = datetime.now(UTC)
    elif change == "detached":
        run.agent_id = None
    elif change == "owner_changed":
        run.user_id = (await make_user(db)).id
    else:
        run.agent_id = (await seed_conversation(db)).agent_id
    await db.commit()
    await _refused(grant)


@pytest.mark.parametrize("purpose", ["followup", "model_routing", "memory", "room_router"])
async def test_auxiliary_calls_need_no_running_chat(
    db: AsyncSession, running: CallSpec, purpose: str
) -> None:
    run = await db.get_one(ConversationRun, running.run_id)
    run.status = "completed"
    run.is_active = False
    await db.commit()
    agent = None if purpose == "room_router" else running.agent_id
    grant = await _attempt(replace(running, purpose=purpose, agent_id=agent, run_id=None))
    assert await decision.open_key(grant, maker=TestSession) == "ok"


async def test_tenant_jobs_have_no_chat_or_actor(running: CallSpec) -> None:
    grant = await _attempt(CallSpec("memory_index", running.tenant_id))
    assert await decision.open_key(grant, maker=TestSession) == "ok"


@pytest.mark.parametrize("purpose", ["chat", "builder", "skill_builder", "image_description"])
async def test_each_running_model_call_keeps_its_actor(running: CallSpec, purpose: str) -> None:
    grant = await _attempt(replace(running, purpose=purpose))
    assert await decision.open_key(grant, maker=TestSession) == "ok"
