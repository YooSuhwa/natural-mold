"""A participant's votes stay within the active tenant under the application role."""

import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.authz.org_context import OrgContext
from app.database import tenant_session
from app.dependencies import CurrentUser, get_identity_db
from app.exceptions import AppError
from app.feature_settings import CHAT_GATE_REVIEW, effective_setting
from app.models.audit_event import AuditEvent
from app.models.conversation_run_input import ConversationRunInput
from app.models.gate_feedback import GateFeedback
from app.models.organization import Tenant
from app.models.user import User
from app.schemas.conversation_gate import GateFeedbackRequest
from app.services.conversation_gate_feedback import review_items, submit_feedback, summary
from app.services.feature_settings_admin import update_my_settings
from app.services.tenants.versioning import etag
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import actor, enqueue_pending
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions


async def _save_while_another_tab_waits(
    db: AsyncSession,
    second: AsyncSession,
    context: OrgContext,
    conversation_id: UUID,
    request: GateFeedbackRequest,
    previous: str,
) -> str:
    await db.execute(
        select(ConversationRunInput.id)
        .where(ConversationRunInput.id == request.audit_event_id)
        .with_for_update()
    )
    holder = await db.scalar(text("SELECT pg_backend_pid()"))
    waiter = await second.scalar(text("SELECT pg_backend_pid()"))
    other_choice = request.model_copy(update={"correct": not request.correct})

    async def stale_tab() -> None:
        with pytest.raises(AppError) as stale:
            await submit_feedback(second, context, conversation_id, other_choice, previous)
        assert stale.value.code == "stale_version"

    async with asyncio.timeout(60), asyncio.TaskGroup() as workers:
        waiting = workers.create_task(stale_tab())
        while not await db.scalar(
            text("SELECT :holder = ANY(pg_blocking_pids(:waiter))"),
            {"holder": holder, "waiter": waiter},
        ):
            if waiting.done():
                await waiting
                pytest.fail("A competing decision must wait until the selected verdict is saved")
        version = await submit_feedback(db, context, conversation_id, request, previous)
    return etag(version)


async def test_gate_feedback_is_only_visible_to_the_active_company(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    first, second = actor(lab, lab.tenant_a), actor(lab, lab.tenant_b)
    org = first.context
    async with tenant_session(None, maker=sessions) as account:
        await get_identity_db(account)
        sender = await account.get_one(User, org.user_id)
        user = CurrentUser(id=sender.id, name=sender.name, email=sender.email)
        await update_my_settings(account, user, org, {CHAT_GATE_REVIEW: True})
    async with tenant_session(org, maker=sessions) as db:
        assert (await effective_setting(db, CHAT_GATE_REVIEW, org)).value is True
        message_id = event_id = await enqueue_pending(db, first)
        db.add(
            AuditEvent(
                id=event_id,
                tenant_id=org.tenant_id,
                org_id=org.org_id,
                actor_type="user",
                actor_user_id=org.user_id,
                owner_user_id=org.user_id,
                target_owner_user_id=org.user_id,
                target_type="conversation",
                target_id=str(first.conversation),
                request_id=str(uuid4()),
                action="conversation.message_send",
                outcome="success",
                event_metadata={
                    "policy_version": "a" * 64,
                    "decision": "allowed",
                    "observed_counts": {"EMAIL": 2},
                },
            )
        )
        await db.commit()
        stored = await db.get_one(ConversationRunInput, message_id)
        observed = await db.get_one(AuditEvent, event_id)
        assert stored.conversation_id == first.conversation and stored.user_id == org.user_id
        assert stored.source == "chat" and stored.sender_conversation_id is None
        assert (
            observed.target_id == str(first.conversation) and observed.actor_user_id == org.user_id
        )
        assert observed.event_metadata and observed.event_metadata["observed_counts"] == {
            "EMAIL": 2
        }
        assert (await effective_setting(db, CHAT_GATE_REVIEW, org)).value is True
        [item] = (await review_items(db, org, first.conversation)).items
        assert item.message_id == message_id and item.audit_event_id == event_id
        for decision in (False, True):
            request = GateFeedbackRequest(audit_event_id=event_id, entity="EMAIL", correct=decision)
            previous = etag(item.updated_at)
            async with tenant_session(org, maker=sessions) as competing:
                changed = await _save_while_another_tab_waits(
                    db, competing, org, first.conversation, request, previous
                )
            [item] = (await review_items(db, org, first.conversation)).items
            assert changed == etag(item.updated_at) and item.correct is decision
    async with tenant_session(second.context, maker=sessions) as db:
        assert (
            await db.scalar(select(GateFeedback).where(GateFeedback.audit_event_id == event_id))
            is None
        )
        assert (
            await db.scalar(
                select(AuditEvent).where(AuditEvent.action == "conversation.gate_feedback")
            )
            is None
        )
        company = await db.get_one(Tenant, second.context.tenant_id)
        assert (await summary(db, company)).confirmed_count == 0
    async with tenant_session(org, maker=sessions) as db:
        [vote] = (
            await db.scalars(select(GateFeedback).where(GateFeedback.audit_event_id == event_id))
        ).all()
        assert vote.correct
        changes = (
            await db.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.action == "conversation.gate_feedback",
                    AuditEvent.target_id == str(vote.id),
                )
                .order_by(AuditEvent.created_at)
            )
        ).all()
        assert [event.event_metadata for event in changes] == [
            {"operation": "create"},
            {"operation": "update"},
        ]
        company = await db.get_one(Tenant, org.tenant_id)
        report = await summary(db, company)
        assert report.confirmed_count == 1 and report.false_positive_rate == 0
        assert any(row.entity == "EMAIL" and row.inputs == 2 for row in report.items)
