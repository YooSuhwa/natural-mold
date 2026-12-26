"""A send follows the run and agent attached to the recorded attempt."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import UUID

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


async def _attempt(spec: CallSpec, credential_id: UUID | None = None) -> Grant:
    route = Route(
        "openai", "gpt-4o-mini", "", transport="agentgateway", credential_id=credential_id
    )
    call = RouteCall(LogicalCall(), spec, route, 5, 5, sends=1)
    ticket = await PostgresLedger(TestSession, limits="off").open(call)
    return Grant(
        ticket.attempt_id, spec.tenant_id, spec.org_id, "openai", "gpt-4o-mini", credential_id
    )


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


@pytest.mark.parametrize(
    ("purpose", "origin_status"),
    [("followup", "completed"), ("model_routing", "queued"), ("memory", "completed")],
)
async def test_auxiliary_send_keeps_the_origin_without_requiring_an_active_run(
    db: AsyncSession,
    running: CallSpec,
    monkeypatch: pytest.MonkeyPatch,
    purpose: str,
    origin_status: str,
) -> None:
    from decimal import Decimal
    from types import ModuleType
    from typing import Any
    from uuid import uuid4

    from sqlalchemy import select

    from app import database
    from app.agent_runtime import lease_owned_model_client
    from app.config import settings
    from app.llm_authz.tokens import verify
    from app.llm_gateway.credentials import auxiliary_chat
    from app.models.execution_contract import ExecutionRequest, Reservation
    from app.models.spend_event import SpendEvent
    from tests.llm_gateway.fakes import ANSWERS

    origin = await db.get_one(ConversationRun, running.run_id)
    origin.status = origin_status
    origin.is_active = origin_status == "queued"
    await db.commit()
    spec = replace(running, purpose=purpose, run_id=None, origin_run_id=origin.id)
    selected = Route(
        "openai",
        "gpt-4o-mini",
        "",
        credential_id=uuid4(),
        input_price=Decimal("0.003"),
        output_price=Decimal("0.01"),
    )

    def transport(lib: ModuleType) -> Any:
        async def reply(request: Any) -> Any:
            assert str(request.url) == "http://gateway.test/openai/v1/chat/completions"
            grant = verify(request.headers["authorization"].removeprefix("Bearer "))
            assert grant.credential_id == selected.credential_id
            assert await decision.open_key(grant, maker=TestSession) == "ok"
            return lib.Response(200, json=ANSWERS["openai"]("완료"))

        return lib.MockTransport(reply)

    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    monkeypatch.setattr(settings, "llm_agentgateway_url", "http://gateway.test")
    monkeypatch.setattr(settings, "llm_authz_token_secret", "fixture" * 8)
    monkeypatch.setattr(lease_owned_model_client, "_new_async_transport", transport)
    async with auxiliary_chat(spec, selected, enabled=True) as chat:
        assert (await chat.ainvoke("분류해 주세요.")).text == "완료"

    [attempt] = (await db.scalars(select(Attempt))).all()
    request = await db.get_one(ExecutionRequest, attempt.request_id)
    assert (request.origin_run_id, request.source_kind, request.state) == (
        origin.id,
        "llm_call",
        "succeeded",
    )
    assert (attempt.run_id, attempt.transport, attempt.purpose) == (None, "agentgateway", purpose)
    assert attempt.token_used_at is not None
    [hold] = (await db.scalars(select(Reservation))).all()
    [cost] = (await db.scalars(select(SpendEvent))).all()
    assert hold.state == "settled" and hold.actual_amount == cost.cost_usd == Decimal("0.07")
    assert (cost.user_id, cost.purpose) == (spec.user_id, purpose)


async def test_authorizer_rechecks_the_saved_key_and_accepts_a_renewed_key(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.credentials.tenant_encryption import seal
    from tests.authz.d04_support import seed_scope
    from tests.authz.e07_support import credential, set_limit

    await seed_scope(db)
    await set_limit(db, allow_system_models=True)
    saved = await credential(db, tenant_id=None, key="initial-fixture")
    monkeypatch.setitem(decision.PROVIDER_API_KEY_MAP, "openai", "environment-fixture")
    spec = CallSpec("memory_index", TEST_TENANT_ID)
    planned = await _attempt(spec, saved.id)
    saved.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    await db.commit()

    with pytest.raises(Refused) as denied:
        await decision.open_key(planned, maker=TestSession)
    assert denied.value.reason == Refusal.CREDENTIAL

    await seal(saved, {"api_key": "renewed-fixture"}, db=db)
    saved.expires_on = None
    await db.commit()
    renewed = await _attempt(spec, saved.id)
    assert await decision.open_key(renewed, maker=TestSession) == "renewed-fixture"
    assert decision.PROVIDER_API_KEY_MAP["openai"] == "environment-fixture"
