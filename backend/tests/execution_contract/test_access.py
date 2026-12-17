from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Pins, check_access
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.credential import Credential
from app.models.execution_contract import ExecutionRequest, Participant
from app.models.organization import OrganizationMember
from app.services.execution_contract.identity import Scope
from app.services.execution_contract.routes import may_fallback, route
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent


async def running(db: AsyncSession, *, prepared=False):
    ctx = unit_context(TEST_USER_ID)
    conv = await db.get(Conversation, await seed_conversation_with_agent())
    assert conv
    run = ConversationRun(
        conversation_id=conv.id,
        agent_id=conv.agent_id,
        user_id=ctx.user_id,
        tenant_id=ctx.tenant_id,
        org_id=ctx.org_id,
        status="running",
        is_active=True,
        source="chat",
        runtime_policy_version=1,
        runtime_materialization_sha256="a" * 64 if prepared else None,
        runtime_materialized_at=datetime.now(UTC) if prepared else None,
    )
    db.add(run)
    await db.flush()
    scope = Scope(ctx.tenant_id, ctx.org_id)
    req = ExecutionRequest(
        **scope.columns(),
        conversation_id=conv.id,
        root_run_id=run.id,
        source_kind="chat",
        source_id=str(uuid4()),
        revision=1,
        accept_key="a" * 64,
        caller_user_id=ctx.user_id,
        target_id=conv.id,
        input_digest="b" * 64,
        digest_key_version="v1",
        config_digest="c" * 64,
        timezone="UTC",
        deadline=datetime.now(UTC) + timedelta(days=1),
        state="running",
    )
    db.add(req)
    await db.flush()
    actor = Participant(
        **scope.columns(),
        request_id=req.request_id,
        run_id=run.id,
        path_id=uuid4(),
        caller_user_id=ctx.user_id,
        actor_agent_id=conv.agent_id,
        run_source="CHAT",
        invoker_type="user",
        resource_owner_user_id=ctx.user_id,
        on_behalf_of_user_id=ctx.user_id,
        credential_subject_user_id=ctx.user_id,
        billing_scope="caller",
        policy_version="1",
    )
    db.add(actor)
    await db.flush()
    return run, actor


@pytest.mark.parametrize("prepared", [False, True])
@pytest.mark.parametrize("revoke", ["membership", "credential"])
async def test_g04_live_recheck(db: AsyncSession, prepared, revoke):
    ctx = unit_context(TEST_USER_ID)
    _, actor = await running(db, prepared=prepared)
    credential = Credential(
        user_id=ctx.user_id,
        org_id=ctx.org_id,
        tenant_id=ctx.tenant_id,
        definition_key="test",
        name="fixture",
        data_encrypted="stub",
        key_id="fixture",
    )
    db.add(credential)
    await db.flush()
    pins = Pins(
        ctx,
        ((credential.id, credential.connection_revision),),
        plan_digest="approved",
        approved_digest="approved",
    )
    pid = actor.participant_id
    await db.commit()
    assert (await check_access(db, pid, "resume", pins)).allowed
    await db.commit()
    if revoke == "membership":
        member = await db.get(OrganizationMember, (ctx.org_id, ctx.user_id))
        assert member
        member.status = "removed"
    else:
        credential.status = "revoked"
    await db.commit()
    for action in ("read", "send", "connect", "publish"):
        assert not (await check_access(db, pid, action, pins)).allowed
        await db.rollback()


def test_g04_no_fallback_after_materialization():
    assert may_fallback("tool_policy", materialized=False, legacy_safe=True)
    assert not may_fallback("tool_policy", materialized=True, legacy_safe=True)
    assert not may_fallback("unknown", materialized=False, legacy_safe=True)
    assert not may_fallback("tool_policy", materialized=False, legacy_safe=False)
    assert route("room_text", uses_tool=True) == "unsupported"
    assert route("goal", web_tool=True) == "unsupported"
    for source in ("api", "trigger", "workflow"):
        assert route(source, interactive=True) == "unsupported"
        assert route(source) == "native"
