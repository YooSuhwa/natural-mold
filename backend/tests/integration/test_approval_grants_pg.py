"""PostgreSQL serializes a human's single-use decision across dispatching workers."""

import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.approvals import recording, service
from app.authz.org_context import OrgContext
from app.database import SessionTenant, tenant_session
from app.models import ApprovalGrant
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.tool_gateway.approval_targets import ApprovalTarget, Subject
from app.tool_gateway.approvals import consume
from tests.authz.i06_rls_lab import RlsLab
from tests.integration.test_approval_recording_order import engine, interrupted, lab

__all__ = ["engine", "interrupted", "lab"]
pytestmark = [pytest.mark.integration, pytest.mark.asyncio]


async def test_only_one_worker_can_use_the_edited_approval(
    lab: RlsLab,
    engine: AsyncEngine,
    interrupted: tuple[OrgContext, UUID, UUID, UUID],
) -> None:
    ctx, agent_id, conversation_id, asked_run_id = interrupted
    scope = Subject(ctx.tenant_id, ctx.org_id, ctx.user_id)
    target = ApprovalTarget("builtin:send", 3, "a" * 64, "b" * 64, "profile", "d" * 64)
    item = service.PendingInterrupt(
        "document-approval",
        {
            "action_requests": [{"name": "send", "tool_call_id": "call", "args": {"items": 1}}],
            "review_configs": [
                {
                    "action_name": "send",
                    "allowed_decisions": ["approve", "edit", "reject"],
                    "approval_target": target.identity(),
                }
            ],
        },
    )
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with tenant_session(ctx, maker=sessions) as db:
        from app.models import ConversationRun

        run = await db.get_one(ConversationRun, asked_run_id)
        [request] = await service.record_pending(
            db, run, [item], origin=service.RunOrigin(agent_name="Agent")
        )
        await db.commit()
        accepted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id,
                agent_id,
                ctx,
                "chat",
                input_preview=None,
                run_source="resume",
                parent_run_id=asked_run_id,
                interrupt_id=item.interrupt_id,
            ),
        )
        answer = {"type": "edit", "edited_action": {"name": "send", "args": {"items": 2}}}
        await recording.claim_resume(
            db,
            parent_run_id=asked_run_id,
            responses={item.interrupt_id: {"decisions": [answer]}},
            actor_id=ctx.user_id,
            resumed_run_id=accepted.run_id,
        )
        grant_id = await db.scalar(
            select(ApprovalGrant.id).where(ApprovalGrant.approval_request_id == request.id)
        )
        assert grant_id is not None
        await db.execute(
            update(ApprovalGrant)
            .where(ApprovalGrant.id == grant_id)
            .values(expires_at=service.now() - timedelta(days=1))
        )
        await db.commit()
    async with tenant_session(SessionTenant(lab.tenant_b), maker=sessions) as db:
        assert await db.get(ApprovalGrant, grant_id) is None

    async def dispatch() -> UUID | None:
        async with tenant_session(ctx, maker=sessions) as db:
            used = await consume(
                db,
                scope=scope,
                grant_id=grant_id,
                asked_run_id=asked_run_id,
                run_id=accepted.run_id,
                call_id="call",
                args_digest=service.digest({"items": 2}),
                target=target,
            )
            await db.commit()
            return used

    winners = await asyncio.gather(*(dispatch() for _ in range(50)))
    assert [winner for winner in winners if winner] == [grant_id]
    async with tenant_session(ctx, maker=sessions) as db:
        grant = await db.get_one(ApprovalGrant, grant_id)
        assert grant.status == "consumed" and grant.consumed_at is not None
        assert grant.consumed_run_id == accepted.run_id
        assert grant.args_digest == service.digest({"items": 2})
