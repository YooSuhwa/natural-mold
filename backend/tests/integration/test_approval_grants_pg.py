"""PostgreSQL serializes a human's single-use decision across dispatching workers."""

import asyncio
from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker

from app.approvals import emergency, recording, service
from app.authz.org_context import OrgContext
from app.database import SessionTenant, tenant_session
from app.models import ApprovalGrant, ConversationRun, ConversationRunToolReceipt, ResourcePolicy
from app.models.resource_policy import ToolCallWindow
from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
from app.services.conversation_run_state import transition_run
from app.tool_gateway.approval_targets import ApprovalTarget, Subject, current_target
from app.tool_gateway.approvals import consume
from app.tool_gateway.contracts import PreparedCall, ToolCallContext
from app.tool_gateway.gateway import Gateway
from tests.authz.i06_rls_lab import RlsLab
from tests.integration.test_approval_recording_order import engine, interrupted, lab
from tests.tool_gateway.test_grant_dispatch import Delivery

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


async def test_concurrent_dispatches_of_one_grant_spend_one_call(
    engine: AsyncEngine,
    interrupted: tuple[OrgContext, UUID, UUID, UUID],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctx, agent_id, conversation_id, asked_run_id = interrupted
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(emergency, "async_session", sessions)
    transport = Delivery()
    tool = transport.descriptor
    call = PreparedCall(tool, "delivery", {"count": 1})
    async with tenant_session(ctx, maker=sessions) as db:
        db.add(
            ResourcePolicy(
                tenant_id=ctx.tenant_id, resource_key=tool.resource_key, max_calls_per_minute=4
            )
        )
        original = await db.get_one(ConversationRun, asked_run_id)
        target, _ = await current_target(
            db,
            Subject(ctx.tenant_id, ctx.org_id, ctx.user_id),
            tool.resource_key,
            call.arguments,
            definition=tool.definition_fingerprint,
            destination=tool.destination_fingerprint,
        )
        action = {
            "name": tool.call_name,
            "tool_call_id": call.call_id,
            "args": dict(call.arguments),
        }
        review = {
            "action_name": tool.call_name,
            "allowed_decisions": ["approve", "reject"],
            "approval_target": target.identity(),
        }
        item = service.PendingInterrupt(
            "document-approval", {"action_requests": [action], "review_configs": [review]}
        )
        [card] = await service.record_pending(
            db, original, [item], origin=service.RunOrigin(agent_name="Agent")
        )
        await db.commit()
        resumed = await admit_chat_execution(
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
        await recording.claim_resume(
            db,
            parent_run_id=asked_run_id,
            responses={item.interrupt_id: {"decisions": [{"type": "approve"}]}},
            actor_id=ctx.user_id,
            resumed_run_id=resumed.run_id,
        )
        run = await db.get_one(ConversationRun, resumed.run_id, with_for_update=True)
        await transition_run(db, run, "running", worker_instance_id="delivery-worker")
        await db.commit()

    gateway = Gateway(transport, timeout_seconds=30)
    scope = ToolCallContext(
        tenant_id=str(ctx.tenant_id),
        org_id=str(ctx.org_id),
        user_id=str(ctx.user_id),
        run_id=str(resumed.run_id),
        conversation_id=str(conversation_id),
    )
    results = await asyncio.gather(*(gateway.execute(scope, call) for _ in range(4)))
    assert transport.sent == [call.call_id]
    assert [result.content for result in results if result.outcome == "success"] == ["delivered"]
    assert all(r.outcome == "success" or r.reason == "approval_unavailable" for r in results)
    async with tenant_session(ctx, maker=sessions) as db:
        grant = await db.scalar(select(ApprovalGrant).filter_by(approval_request_id=card.id))
        assert grant and grant.status == "consumed" and grant.consumed_run_id == resumed.run_id
        receipt = await db.get_one(ConversationRunToolReceipt, (resumed.run_id, call.call_id))
        assert receipt.approval_grant_id == grant.id and receipt.outcome == "success"
        assert (
            await db.scalar(
                select(func.sum(ToolCallWindow.calls)).where(
                    ToolCallWindow.tenant_id == ctx.tenant_id,
                    ToolCallWindow.user_id == ctx.user_id,
                    ToolCallWindow.resource_key == tool.resource_key,
                )
            )
            == 1
        )
