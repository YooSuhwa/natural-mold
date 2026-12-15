"""Recover checked final answers after the worker's actual terminal transaction commits."""

import asyncio
import logging
from uuid import UUID, uuid4

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_work_audience import RoomRunDetailAudience, require_room_work_audience
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import (
    read_room_text_policy,
    recheck_room_policy,
    room_text_commands_available,
)
from app.conversation_gate.stream_text import checked_message_text
from app.database import platform_session, tenant_session
from app.exceptions import AppError
from app.guardrails.pinning import ADMISSION_METADATA_KEY, admission_policy_for_run
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_assignment_status_journal import queue_requester_updates
from app.services.room_generated_result import enqueue_requested_result_file
from app.services.room_journal import append_event
from app.services.room_result_grade import current_room_result_is_public, latest_room_result_run
from app.services.room_run_result_source import load_room_run_result_source

logger = logging.getLogger(__name__)
_SCAN_LIMIT = 32
_CONCURRENCY = 4
_scan_after: UUID | None = None


def _completed() -> Select[tuple[RoomAssignmentRun, RoomAssignment, RoomRequest, ConversationRun]]:
    p, a, q, run = RoomAssignmentRun, RoomAssignment, RoomRequest, ConversationRun
    return (
        select(p, a, q, run)
        .join(a, a.id == p.assignment_id)
        .join(q, q.id == p.request_id)
        .join(run, run.id == p.run_id)
        .where(
            a.room_id == p.room_id,
            q.room_id == p.room_id,
            q.id == a.request_id,
            a.binding_id == p.binding_id,
            run.conversation_id == p.conversation_id,
            run.org_id == p.org_id,
            run.tenant_id == p.tenant_id,
            run.user_id == q.requester_user_id,
            run.agent_id == a.agent_id,
            p.observed_status == "completed",
            p.stop_code.is_(None),
            (~a.is_current) | ((a.status == "completed") & a.hold_reason.is_(None)),
            run.status == "completed",
            run.is_active.is_(False),
            run.metadata_json[ADMISSION_METADATA_KEY]["surface"].as_string() == "room_text",
        )
    )


async def _authorized(
    db: AsyncSession, actor: OrgContext, run_id: UUID
) -> tuple[RoomAssignmentRun, RoomAssignment, RoomRequest, ConversationRun] | None:
    record = (
        (
            await db.execute(
                _completed().where(
                    RoomAssignmentRun.run_id == run_id,
                    RoomRequest.org_id == actor.org_id,
                    RoomRequest.tenant_id == actor.tenant_id,
                    RoomRequest.requester_user_id == actor.user_id,
                )
            )
        )
        .tuples()
        .one_or_none()
    )
    if record is None:
        return None
    physical, assignment, request, run = record
    grant = await require_room_work_audience(
        db,
        actor,
        physical.room_id,
        RoomRunDetailAudience(request.id, assignment.id, run.id),
    )
    if grant.member_period_id != request.member_period_id:
        return None
    return physical, assignment, request, run


async def recover_room_result(actor: OrgContext, run_id: UUID) -> UUID | None:
    async with tenant_session(actor) as db:
        rows = await _authorized(db, actor, run_id)
        if rows is None:
            return None
        physical, assignment, _, run = rows
        source_policy = admission_policy_for_run(run.metadata_json, actor.tenant_id)
        if source_policy is None or source_policy.surface != "room_text":
            return None
        source = await load_room_run_result_source(
            db, run_id=run_id, assignment_id=assignment.id, actor=actor
        )
        if source is None:
            return None
        policy = await read_room_text_policy(db, actor.tenant_id)
        room_id = physical.room_id
    safe = await checked_message_text(policy, source.body, direction="egress")
    if not safe.strip():
        return None

    async with tenant_session(actor) as db:
        await lock_room_command(db, actor, room_id)
        rows = await _authorized(db, actor, run_id)
        if rows is None:
            return None
        physical, assignment, request, run = rows
        if admission_policy_for_run(run.metadata_json, actor.tenant_id) != source_policy:
            return None
        trace = await db.scalar(
            select(MessageEvent.id).where(
                MessageEvent.id == source.trace_id,
                MessageEvent.conversation_id == run.conversation_id,
                MessageEvent.assistant_msg_id == str(run.id),
                MessageEvent.status == "completed",
            )
        )
        if trace is None:
            return None
        await recheck_room_policy(db, actor.tenant_id, policy)
        result = await db.scalar(
            select(RoomAssignmentResult).where(RoomAssignmentResult.run_id == run.id)
        )
        if result is None:
            room_safe = (
                not source.requires_review
                and assignment.is_current
                and await latest_room_result_run(db, assignment, run_id)
                and await current_room_result_is_public(
                    db, assignment=assignment, physical=physical
                )
            )
            result = RoomAssignmentResult(
                id=uuid4(),
                tenant_id=actor.tenant_id,
                org_id=actor.org_id,
                room_id=room_id,
                request_id=request.id,
                assignment_id=assignment.id,
                run_id=run.id,
                conversation_id=physical.conversation_id,
                trace_id=trace,
                ordinal=source.ordinal,
                frame=source.frame,
                version=1,
                body=safe,
                source_policy_version=source_policy.version,
                policy_version=policy.version,
                policy_semantic_digest=room_policy_semantic_digest(policy),
                detector_version=policy.detector_version,
                was_room_safe=room_safe,
            )
            db.add(result)
            await db.flush()
            await append_event(
                db,
                actor,
                room_id=room_id,
                origin_kind="run",
                origin_id=run_id,
                ordinal=source.ordinal,
                frame=source.frame,
                kind="result.published",
                audience="room" if room_safe else "requester",
                recipient_user_id=None if room_safe else request.requester_user_id,
                policy_version=policy.version,
                request_id=request.id,
                assignment_id=assignment.id,
                object_version=1,
                attempt_no=assignment.attempt_no,
                is_current=assignment.is_current,
            )
            # A worker can finish before its checked preview exists. The requester
            # needs a new assignment version to see the updated publish control.
            if not room_safe and assignment.is_current:
                await queue_requester_updates(db, actor, room_id, request.id, [assignment.id])
        await enqueue_requested_result_file(db, actor, result=result, assignment=assignment)
        result_id = result.id
        await db.commit()
        return result_id


async def _recover_one(slot: asyncio.Semaphore, actor: OrgContext, run_id: UUID) -> None:
    async with slot:
        try:
            await recover_room_result(actor, run_id)
        except AppError as error:
            logger.debug("Room result deferred run=%s code=%s", run_id, error.code)
        except Exception as error:
            logger.warning("Room result deferred run=%s error=%s", run_id, type(error).__name__)


async def recover_room_results() -> None:
    """Page through completed run IDs and retry unresolved answers in their own tenants."""
    global _scan_after
    if not room_text_commands_available():
        return
    p, q = RoomAssignmentRun, RoomRequest
    query = (
        _completed()
        .with_only_columns(p.run_id, q.tenant_id, q.org_id, q.requester_user_id)
        .where(
            ~select(RoomAssignmentResult.id).where(RoomAssignmentResult.run_id == p.run_id).exists()
        )
        .order_by(p.run_id)
        .limit(_SCAN_LIMIT)
    )
    if _scan_after is not None:
        query = query.where(p.run_id > _scan_after)
    async with platform_session("rooms.result_recovery") as db:
        rows = (await db.execute(query)).all()
    _scan_after = rows[-1][0] if len(rows) == _SCAN_LIMIT else None
    slot = asyncio.Semaphore(_CONCURRENCY)
    await asyncio.gather(
        *(
            _recover_one(
                slot, OrgContext(tenant_id=tenant_id, org_id=org_id, user_id=user_id), run_id
            )
            for run_id, tenant_id, org_id, user_id in rows
        )
    )
