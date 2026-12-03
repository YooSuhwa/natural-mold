"""Persist a Room run with a priced model, its requester-owned credential and actor policy."""

from decimal import Decimal

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import AgentConfig
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.feature_settings import ROOM_ALLOW_UNMEASURED_COST, with_feature
from app.models.agent_lifecycle import ConversationRunAgent
from app.models.model import Model
from app.models.organization import Tenant
from app.tenancy.attribution import attribute_run
from tests.authz.f05_support import secret
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def seed_prepared_room(
    db: AsyncSession,
) -> tuple[ExecutionRows, Model, RoomExecutionContext, AgentConfig]:
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    rows = await seed_unit_room_execution(db)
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
    model = await db.get(Model, rows.agent.model_id)
    tenant = await db.get(Tenant, rows.actor.tenant_id)
    assert model is not None and tenant is not None
    tenant.settings = with_feature(tenant.settings, ROOM_ALLOW_UNMEASURED_COST, False)
    credential = await secret(db, rows.actor.user_id, "prepared-model-fixture", "openai")
    model.provider = "openai"
    model.default_credential_id = credential.id
    model.model_name = "room-test"
    model.cost_per_input_token = Decimal(0)
    model.cost_per_output_token = Decimal(0)
    await db.commit()
    room = await room_context_for_run(db, rows.run.id, actor=rows.actor, authz=authz)
    assert room is not None
    cfg = AgentConfig(
        provider=model.provider,
        model_name=model.model_name,
        model_id=str(model.id),
        api_key="prepared-model-fixture",
        resolved_model_credential_id=str(credential.id),
        resolved_model_credential_version=credential.updated_at.isoformat(),
        model_default_credential_id=str(credential.id),
        base_url=None,
        system_prompt="test",
        tools_config=[],
        org_context=room,
        thread_id=str(room.conversation_id),
        user_id=str(room.user_id),
        caller_user_id=str(room.user_id),
        agent_id=str(room.agent_id),
        agent_owner_user_id=str(room.agent_owner_user_id),
        identity_mode=room.identity_mode,
        credential_subject_user_id=str(room.credential_subject_user_id),
        agent_runtime_name=rows.agent.runtime_name,
    )
    return rows, model, room, cfg
