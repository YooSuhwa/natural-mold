"""Receipts and bounded summaries for work started from the managed main conversation."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.independent_job_history import readable_job_conversations
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import (
    GatePolicy,
    current_web_ingress_policy,
    read_private_text_policy,
)
from app.conversation_runs.labels import render
from app.conversation_runs.sources import SUBAGENT_RESULT
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.models.moldy import MoldyDelivery, MoldyOutbox, MoldyRequest, MoldyStep, MoldyWork
from app.schemas.moldy import MainContext, WorkView
from app.services.independent_jobs import jobs_allowed, owned_run
from app.services.moldy_context import resolve_main_target
from app.services.moldy_sessions import owner


async def eligible(
    db: AsyncSession, ctx: OrgContext, job: IndependentChatJob, *, destination: UUID | None = None
) -> tuple[MoldyWork, GatePolicy] | None:
    if not (
        settings.inbox_agent_sources_enabled
        and settings.independent_chat_jobs_enabled
        and job.origin == "user"
        and job.notify_parent
        and job.cancel_requested_at is None
    ):
        return None
    try:
        row = (
            await db.execute(
                select(MoldyWork, MoldyStep)
                .join(MoldyStep, MoldyStep.work_id == MoldyWork.id)
                .where(
                    private_scope_predicate(MoldyWork, ctx),
                    private_scope_predicate(MoldyStep, ctx),
                    MoldyStep.independent_job_id == job.id,
                    MoldyStep.original_run_id == job.parent_run_id,
                    MoldyWork.operation == "task.start",
                    MoldyWork.execution_mode.in_(("self", "delegated")),
                    MoldyWork.state == "running",
                    MoldyStep.state == "running",
                )
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if not row or not await jobs_allowed(db, ctx, user_started=True):
            return None
        work, step = row
        original = await owned_run(db, job.parent_conversation_id, job.parent_run_id, ctx)
        marker = (original.metadata_json or {}).get("moldy_platform_read")
        if not marker:
            return None
        main = MainContext.model_validate(marker)
        if (main.main_conversation_id, main.main_generation, str(main.context_revision)) != (
            work.conversation_id,
            work.main_generation,
            step.target_version,
        ):
            return None
        if destination is None or destination == job.parent_conversation_id:
            await resolve_main_target(db, ctx, job.parent_conversation_id, main)
        else:
            from app.authz.moldy_tasks import result_successor

            previous = await resolve_main_target(
                db, ctx, job.parent_conversation_id, main, replay=True
            )
            if (
                not previous
                or previous.active
                or previous.context_revision != main.context_revision
                or previous.checkpoint_id != main.checkpoint_id
                or (original.metadata_json or {}).get("moldy_context_policy")
                != (await read_private_text_policy(db, ctx.tenant_id)).version
            ):
                return None
            active = await result_successor(db, ctx, previous, destination)
            if active is None:
                return None
            await resolve_main_target(
                db, ctx, destination, MainContext.model_validate(active, from_attributes=True)
            )
        if not await readable_job_conversations(db, ctx, job_ids=[job.id], propagate_outage=True):
            return None
        policy = await current_web_ingress_policy(db, ctx.tenant_id)
        if step.policy_ref not in policy.accepted_versions() or (
            policy.mode != "off" and not settings.conversation_gate_web_enabled
        ):
            return None
        return work, policy
    except AppError as exc:
        if exc.status not in (403, 404, 409):
            raise
        return None


async def record(
    db: AsyncSession, ctx: OrgContext, work: MoldyWork, run_id: UUID, row: ConversationRunInput
) -> None:
    private_policy = await read_private_text_policy(db, ctx.tenant_id)
    db.add(
        MoldyRequest(
            **owner(ctx),
            operation="return.policy",
            request_id=row.id,
            request_hash=private_policy.version,
            target_id=run_id,
            main_generation=work.main_generation,
        )
    )
    work.revision += 1
    work.read_at = None
    event = MoldyOutbox(
        **owner(ctx),
        work_id=work.id,
        source_ref=run_id,
        kind="task.result",
        revision=work.instruction_revision,
    )
    db.add(event)
    await db.flush()
    db.add(
        MoldyDelivery(
            **owner(ctx),
            event_id=event.id,
            destination_ref=row.conversation_id,
            receipt=row.id,
            state="queued",
        )
    )


async def is_result(db: AsyncSession, ctx: OrgContext, row: ConversationRunInput) -> bool:
    if row.source != SUBAGENT_RESULT:
        return False
    if await db.scalar(
        select(MoldyDelivery.id).where(
            private_scope_predicate(MoldyDelivery, ctx),
            MoldyDelivery.destination_ref == row.conversation_id,
            MoldyDelivery.receipt == row.id,
        )
    ):
        return True
    return (
        await db.scalar(
            select(IndependentChatJob.id).where(
                private_scope_predicate(IndependentChatJob, ctx),
                IndependentChatJob.id == row.sender_task_id,
                IndependentChatJob.origin == "user",
            )
        )
        is not None
    )


async def result_policy(db: AsyncSession, ctx: OrgContext, row: ConversationRunInput) -> GatePolicy:
    private = await read_private_text_policy(db, ctx.tenant_id)
    saved = await db.scalar(
        select(MoldyRequest)
        .where(
            private_scope_predicate(MoldyRequest, ctx),
            MoldyRequest.operation == "return.policy",
            MoldyRequest.request_id == row.id,
        )
        .execution_options(populate_existing=True)
    )
    if saved:
        if saved.request_hash != private.version or saved.target_id != row.sender_run_id:
            raise GateRejected(GateReason.STALE_POLICY)
    elif private.minimums:
        raise GateRejected(GateReason.STALE_POLICY)
    return private


async def verify(
    db: AsyncSession, ctx: OrgContext, row: ConversationRunInput
) -> tuple[IndependentChatJob, GatePolicy]:
    job = await db.scalar(
        select(IndependentChatJob)
        .where(
            private_scope_predicate(IndependentChatJob, ctx),
            IndependentChatJob.id == row.sender_task_id,
            IndependentChatJob.child_conversation_id == row.sender_conversation_id,
            IndependentChatJob.result_delivered_run_id == row.sender_run_id,
            IndependentChatJob.parent_agent_id == row.agent_id,
        )
        .execution_options(populate_existing=True)
    )
    if (
        not job
        or row.source != SUBAGENT_RESULT
        or row.delivery_key != f"{job.id}:{row.sender_run_id}:success"
        or not (target := await eligible(db, ctx, job, destination=row.conversation_id))
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    work, policy = target
    await result_policy(db, ctx, row)
    receipt = await db.scalar(
        select(MoldyDelivery.id)
        .join(MoldyOutbox, MoldyOutbox.id == MoldyDelivery.event_id)
        .where(
            private_scope_predicate(MoldyDelivery, ctx),
            private_scope_predicate(MoldyOutbox, ctx),
            MoldyDelivery.receipt == row.id,
            MoldyDelivery.destination_ref == row.conversation_id,
            MoldyOutbox.kind == "task.result",
            MoldyOutbox.work_id == work.id,
            MoldyOutbox.revision == work.instruction_revision,
            MoldyOutbox.source_ref == row.sender_run_id,
        )
    )
    if not receipt:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return job, policy


async def verify_admission(
    db: AsyncSession, ctx: OrgContext, row: ConversationRunInput, *, claim: bool = False
) -> GatePolicy:
    from app.conversation_gate.ingress import RESULT_NOTICE, admit_result_notice
    from app.conversation_gate.policy import compatibility_version
    from app.conversation_runs.inbox import AgentInput, inbox_gate_value
    from app.guardrails.pinning import admission_policy_for_input, pin_admission_guardrails
    from app.services.conversation_run_queue_persistence import InputSender

    job, policy = await verify(db, ctx, row)
    details = {"task-id": str(job.id), "agent-name": "subagent", "status": "success"}
    expected = render(SUBAGENT_RESULT, RESULT_NOTICE, details)
    if (
        row.input_payload
        != {"messages": [{"role": "user", "content": expected, "id": str(row.id)}]}
        or row.attachment_ids
        or row.priority != -1
        or not row.delivery_key
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    pinned = admission_policy_for_input(row, ctx)
    if (
        claim
        and pinned is None
        and row.status == "pending"
        and row.run_id is None
        and row.admission_policy_version == compatibility_version(ctx.tenant_id)
    ):
        post = AgentInput(
            conversation_id=row.conversation_id,
            context=ctx,
            source="subagent_result",
            text=RESULT_NOTICE,
            delivery_key=row.delivery_key,
            sender=InputSender(row.sender_conversation_id, row.sender_run_id, row.sender_task_id),
            details=details,
            separate_turn=True,
        )
        scope, value = inbox_gate_value(post)
        proof = await admit_result_notice(policy, scope, value)
        _, current = await verify(db, ctx, row)
        if current != policy:
            raise GateRejected(GateReason.STALE_POLICY)
        row.admission_policy_version = None
        pin_admission_guardrails(row, proof)
        await db.flush()
        pinned = admission_policy_for_input(row, ctx)
    if pinned != policy:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return policy


async def result_payload(db: AsyncSession, ctx: OrgContext, row: ConversationRunInput) -> dict:
    from app.async_tasks.results import task_answer

    job, policy = await verify(db, ctx, row)
    if row.sender_run_id is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    raw = await task_answer(db, job, ctx, run_id=row.sender_run_id)
    private = await result_policy(db, ctx, row)
    guarded = await inspect_text(private, raw, direction="egress")
    excerpt = (await inspect_text(private, guarded))[:1200]
    _, current = await verify(db, ctx, row)
    if current.version != policy.version:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if len(guarded) > 1200:
        excerpt += "… (이후 내용은 업무 상세에서 확인하세요.)"
    text = render(SUBAGENT_RESULT, excerpt, {"task-id": str(job.id), "status": "success"})
    return {"messages": [{"role": "user", "content": text, "id": str(row.id)}]}


def _receipts(ctx: OrgContext, ids: list[UUID] | None):
    from sqlalchemy import and_

    from app.authz.conversation_input_scope import owned_input_predicate
    from app.authz.conversation_run_scope import private_run_predicate
    from app.models.chat_notification_outbox import ChatNotificationOutbox
    from app.models.notification import Notification

    return (
        select(
            MoldyOutbox,
            MoldyDelivery,
            ConversationRunInput.status,
            ConversationRun.status,
            Notification,
        )
        .select_from(MoldyOutbox)
        .join(MoldyWork, MoldyWork.id == MoldyOutbox.work_id)
        .join(MoldyDelivery, MoldyDelivery.event_id == MoldyOutbox.id)
        .join(ConversationRunInput, ConversationRunInput.id == MoldyDelivery.receipt)
        .outerjoin(
            ConversationRun,
            and_(ConversationRun.id == ConversationRunInput.run_id, private_run_predicate(ctx)),
        )
        .outerjoin(
            ChatNotificationOutbox,
            and_(
                ChatNotificationOutbox.source_id == ConversationRunInput.sender_task_id,
                ChatNotificationOutbox.run_id == MoldyOutbox.source_ref,
                ChatNotificationOutbox.kind == "chat_task.completed",
                private_scope_predicate(ChatNotificationOutbox, ctx),
            ),
        )
        .outerjoin(
            Notification,
            and_(
                Notification.id == ChatNotificationOutbox.notification_id,
                Notification.target_id == ChatNotificationOutbox.id,
                private_scope_predicate(Notification, ctx),
            ),
        )
        .where(
            private_scope_predicate(MoldyOutbox, ctx),
            private_scope_predicate(MoldyDelivery, ctx),
            private_scope_predicate(MoldyWork, ctx),
            owned_input_predicate(ctx),
            MoldyOutbox.kind == "task.result",
            *((MoldyOutbox.work_id.in_(ids),) if ids is not None else ()),
            MoldyOutbox.revision == MoldyWork.instruction_revision,
            ConversationRunInput.conversation_id == MoldyDelivery.destination_ref,
            ConversationRunInput.sender_run_id == MoldyOutbox.source_ref,
        )
    )


async def attach_status(db: AsyncSession, ctx: OrgContext, items: dict[UUID, WorkView]) -> None:
    if not items:
        return
    for event, delivery, status, run, notice in await db.execute(_receipts(ctx, list(items))):
        item = items[event.work_id]
        if item.state != "completed":
            continue
        item.result_refs = [event.source_ref]
        item.read_at = delivery.read_at or (notice.read_at if notice else None)
        if not item.read_at:
            item.allowed_actions.append("mark_read")
        if run == "completed":
            item.summary_state = "completed"
        elif run in ("running", "queued", "interrupted"):
            item.summary_state = "running"
        elif status == "pending":
            item.summary_state = "waiting"
        else:
            item.summary_state = "failed"


async def acknowledge(db: AsyncSession, ctx: OrgContext, work: MoldyWork) -> None:
    from datetime import UTC, datetime

    from app.authz.notification_queries import mark_read
    from app.services.moldy_work_target import changed

    record = (await db.execute(_receipts(ctx, [work.id]))).one_or_none()
    if not record:
        raise changed()
    _, delivery, _, _, notice = record
    work.read_at = delivery.read_at = delivery.read_at or datetime.now(UTC)
    if notice:
        await mark_read(db, ctx, notice.id)


async def unread_count(
    db: AsyncSession, ctx: OrgContext, main_id: UUID | None, generation: int
) -> int:
    from app.models.notification import Notification

    if main_id is None:
        return 0
    pending = (
        await db.scalars(
            _receipts(ctx, None)
            .where(
                MoldyWork.conversation_id == main_id,
                MoldyWork.main_generation == generation,
                MoldyDelivery.read_at.is_(None),
                Notification.read_at.is_(None),
            )
            .with_only_columns(ConversationRunInput.sender_task_id)
        )
    ).all()
    ids = list({job for job in pending if job})
    total = 0
    for offset in range(0, len(ids), 100):
        total += len(await readable_job_conversations(db, ctx, job_ids=ids[offset : offset + 100]))
    return total
