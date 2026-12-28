"""An accepted decision cannot authorize execution for a suspended member."""

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.chat_recovery.fence import run_fence_scope
from app.models import ApprovalGrant, ConversationRunToolReceipt, OrganizationMember, TenantMember
from app.tool_gateway.contracts import Allow
from app.tool_gateway.dispatch import begin_dispatch
from app.tool_gateway.gateway import Gateway
from tests.tool_gateway.test_grant_dispatch import Delivery, _setup
from tests.tool_gateway.test_grant_graph import owner


@pytest.mark.parametrize("membership", ["organization", "tenant"])
@pytest.mark.parametrize("worker", [False, True], ids=["chat", "worker"])
@pytest.mark.parametrize("edited", [False, True], ids=["approved", "edited"])
async def test_suspension_after_decision_prevents_grant_consumption(
    db: AsyncSession, membership: str, worker: bool, edited: bool
) -> None:
    ctx, call, run = await _setup(db, edited=edited)
    transport = Delivery()
    gateway = Gateway(transport, timeout_seconds=30)
    grant = await db.scalar(select(ApprovalGrant))
    assert grant and grant.decided_by == grant.subject_user_id == run.user_id
    decision = "edited" if edited else "approved"
    assert grant.status == decision and grant.consumed_at is None

    with run_fence_scope(await owner(db, run, worker)):
        ready = await gateway.prepare(ctx, call.call_id, call.descriptor.call_name, call.arguments)
        assert isinstance(ready, Allow)
        if membership == "organization":
            member = await db.get_one(OrganizationMember, (run.org_id, run.user_id))
        else:
            member = await db.get_one(TenantMember, (run.tenant_id, run.user_id))
        assert member.status == "active"
        member.status = "suspended"
        await db.commit()

        assert (await begin_dispatch(ctx, ready.call, None)).refusal
        assert (await gateway.execute(ctx, ready.call)).outcome == "refused"

    assert not transport.sent
    await db.refresh(grant)
    assert grant.status == decision and grant.consumed_at is None and grant.consumed_run_id is None
    assert await db.get(ConversationRunToolReceipt, (run.id, call.call_id)) is None
