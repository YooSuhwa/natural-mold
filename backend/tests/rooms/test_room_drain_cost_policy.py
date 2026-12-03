"""Disabling new room work and tightening the cost policy are independent changes."""

from decimal import Decimal
from typing import Literal

import pytest
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_call_guard import RoomCallGuard
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_run
from app.config import settings
from app.conversation_gate.policy import read_admission_policy
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, ROOM_ALLOW_UNMEASURED_COST, with_feature
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.model import Model
from app.models.organization import Organization, Tenant
from app.models.room_work import RoomRequest
from app.services.conversation_agent_context import resolve_agent_context
from app.services.room_work import admit_room_request
from app.services.room_work_budget import RoomBudgetExceeded
from app.services.tenants.versioning import bump_timestamp
from app.tenancy.attribution import attribute_run
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_message
from tests.rooms.room_execution_fixture import seed_unit_room_execution


@pytest.mark.usefixtures("room_share_sessions")
@pytest.mark.parametrize("policy_layer", ["company", "organization"])
async def test_running_room_sends_after_rollout_stop_until_cost_policy_refuses(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    policy_layer: Literal["company", "organization"],
) -> None:
    rows = await seed_unit_room_execution(db)
    tenant = await db.get_one(Tenant, rows.actor.tenant_id)
    organization = await db.get_one(Organization, rows.actor.org_id)
    assert rows.agent.model_id is not None
    model = await db.get_one(Model, rows.agent.model_id)
    use_model = (f"user:{rows.actor.user_id}", "can_use", f"llm_model:{model.id}")
    authz = await bind_request_authz(direct_work_authz(rows.room, [rows.agent], extra=[use_model]))
    model.provider = "e2e_scripted"
    model.cost_per_input_token = model.cost_per_output_token = Decimal("0.001")
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    db.add(
        ConversationRunAgent(
            run_id=rows.run.id,
            agent_id=rows.agent.id,
            agent_id_snapshot=rows.agent.id,
            role="root",
            path=[],
            identity_mode_at_accept=rows.agent.identity_mode,
            **attribute_run("chat", rows.actor, rows.agent).participant_columns(),
        )
    )
    pending = await make_direct_message(db, rows.room, rows.period, [rows.agent.id])
    await db.commit()
    scope = await room_context_for_run(db, rows.run.id, actor=rows.actor, authz=authz)
    cfg = await resolve_agent_context(
        db,
        rows.conversation.id,
        CurrentUser(id=scope.user_id, name="Requester", email="requester@example.test"),
        context=scope,
        include_subagents=False,
    )
    guard = RoomCallGuard.for_config(cfg)
    assert guard is not None
    provider = guard.model(
        FakeListChatModel(responses=["first", "drained", "unexpected"]), model.id
    )
    await db.commit()
    assert (await provider.ainvoke("first call")).content == "first"

    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    await db.commit()
    assert (await read_admission_policy(db, tenant.id)).version != pending.policy_version
    with pytest.raises(AppError) as denied:
        await admit_room_request(db, rows.actor, message_id=pending.id, agent_ids=[rows.agent.id])
    assert denied.value.code == "ROOM_READ_ONLY"
    assert not await db.scalar(select(RoomRequest.id).where(RoomRequest.message_id == pending.id))
    await db.commit()
    assert (await provider.ainvoke("next call on the same run")).content == "drained"

    owner = tenant if policy_layer == "company" else organization
    owner.settings = with_feature(owner.settings, ROOM_ALLOW_UNMEASURED_COST, False)
    await db.commit()
    with pytest.raises(RoomBudgetExceeded) as cost:
        await provider.ainvoke("another call on the same run")
    assert cost.value.reason == "unquoted_model"
