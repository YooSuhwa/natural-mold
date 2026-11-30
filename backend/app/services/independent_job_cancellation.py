from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.independent_job_history import readable_job_conversations
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.error_codes import resume_not_found
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.independent_chat_job import IndependentChatJob
from app.services.conversation_run_state import request_cancel_run
from app.services.independent_job_runs import current_job_run


async def get_cancelable_job(
    db: AsyncSession, conversation_id: UUID, job_id: UUID, context: OrgContext
) -> IndependentChatJob:
    # A replayed link cannot disclose child status after its delegation was revoked.
    # Resolve remote decisions before acquiring the mutation row lock.
    if job_id not in await readable_job_conversations(db, context, job_ids=[job_id]):
        raise resume_not_found()
    job = await db.scalar(
        select(IndependentChatJob)
        .where(
            private_scope_predicate(IndependentChatJob, context),
            IndependentChatJob.id == job_id,
            IndependentChatJob.parent_conversation_id == conversation_id,
        )
        .with_for_update()
    )
    if job is None:
        raise resume_not_found()
    return job


async def drop_follow_ups(db: AsyncSession, job: IndependentChatJob) -> bool:
    """A stopped task does not start again for a follow-up its run never took."""
    inputs = await db.execute(
        update(ConversationRunInput)
        .where(
            ConversationRunInput.conversation_id == job.child_conversation_id,
            ConversationRunInput.sender_task_id == job.id,
            ConversationRunInput.status == "pending",
        )
        .values(status="canceled", revision=ConversationRunInput.revision + 1)
        .returning(ConversationRunInput.id)
        .execution_options(synchronize_session=False)
    )
    steers = await db.execute(
        update(ConversationRunSteer)
        .where(
            ConversationRunSteer.conversation_id == job.child_conversation_id,
            ConversationRunSteer.sender_task_id == job.id,
            ConversationRunSteer.status.in_(("pending", "held")),
            ConversationRunSteer.delivery_started_at.is_(None),
        )
        .values(status="needs_review")
        .returning(ConversationRunSteer.id)
        .execution_options(synchronize_session=False)
    )
    return inputs.first() is not None or steers.first() is not None


async def request_job_cancellation(
    db: AsyncSession, job: IndependentChatJob, context: OrgContext
) -> UUID | None:
    run = await current_job_run(db, job, context, lock=True)
    if run is None or job.timed_out_at is not None:
        return None
    working = run.status in {"queued", "running", "canceling", "interrupted"}
    if not working and (job.origin != "agent" or not job.result_owed):
        return None
    pending = await drop_follow_ups(db, job)
    if not working and not pending:
        # A result already earned by a completed task may still be in transit.
        return None
    job.cancel_requested_at = job.cancel_requested_at or datetime.now(UTC)
    job.result_owed = False
    if not working:
        # The old run is already done, but its queued follow-up was still cancellable.
        return None
    if run.status == "interrupted":
        # An interrupted run is terminal; revoke its pending approvals and keep
        # the durable job cancellation so an already-accepted resume cannot act.
        await db.execute(
            update(ApprovalRequest)
            .where(
                ApprovalRequest.tenant_id == job.tenant_id,
                ApprovalRequest.org_id == job.org_id,
                ApprovalRequest.conversation_id == job.child_conversation_id,
                ApprovalRequest.run_id == run.id,
                ApprovalRequest.status == "pending",
            )
            .values(
                status="canceled",
                channel="chat",
                reason="independent_job_canceled",
                decided_at=datetime.now(UTC),
                decision_no=ApprovalRequest.decision_no + 1,
            )
        )
        return None
    await request_cancel_run(db, run, reason="stop")
    return run.id


async def cancel_children_for_parent(
    db: AsyncSession, *, conversation_id: UUID, run_id: UUID, context: OrgContext
) -> list[UUID]:
    jobs = (
        await db.scalars(
            select(IndependentChatJob)
            .where(
                private_scope_predicate(IndependentChatJob, context),
                IndependentChatJob.parent_conversation_id == conversation_id,
                IndependentChatJob.parent_run_id == run_id,
            )
            .order_by(IndependentChatJob.id)
            .with_for_update()
        )
    ).all()
    cancel_ids: list[UUID] = []
    for job in jobs:
        if (run_to_stop := await request_job_cancellation(db, job, context)) is not None:
            cancel_ids.append(run_to_stop)
    return cancel_ids
