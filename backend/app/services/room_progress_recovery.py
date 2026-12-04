"""Publish a checked native Room prefix from its committed physical source position."""

from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.authz.conversation_run_scope import owned_run_predicate
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof
from app.authz.organization_execution_locks import lock_query
from app.authz.room_execution_scope import room_context_for_run
from app.authz.room_physical_source import matches_room_source
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import read_room_text_policy, recheck_room_policy
from app.database import tenant_session
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.room_progress import RoomProgressSource
from app.models.room_work import RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_journal import append_event
from app.services.room_progress_projection import checked_room_progress_text, progress_source_digest
from app.services.room_run_progress_source import load_room_run_progress_source


async def _owner_is_running(
    db: AsyncSession,
    actor: OrgContext,
    run_id: UUID,
    generation: int,
    *,
    lock: bool = False,
) -> bool:
    run = ConversationRun
    statement = select(run).where(
        run.id == run_id,
        run.tenant_id == actor.tenant_id,
        run.org_id == actor.org_id,
        owned_run_predicate(actor),
        run.status == "running",
        run.is_active,
        run.cancel_requested_at.is_(None),
        run.owner_generation == generation,
        run.owner_token.is_not(None),
        run.worker_instance_id.is_not(None),
        select(RoomAssignmentRun.id)
        .join(RoomRequest, RoomRequest.id == RoomAssignmentRun.request_id)
        .where(
            matches_room_source(),
            RoomRequest.room_id == RoomAssignmentRun.room_id,
            RoomAssignmentRun.run_id == run.id,
            RoomAssignmentRun.conversation_id == run.conversation_id,
            RoomAssignmentRun.observed_status.is_(None),
            RoomAssignmentRun.stop_code.is_(None),
        )
        .exists(),
    )
    # A finishing or replaced owner may already hold its physical row. Let it commit; a
    # later wake may revisit ongoing work. Never make a worker wait for our room locks.
    if lock:
        statement = statement.options(load_only(run.id)).with_for_update(
            read=True, of=run, skip_locked=True
        )
        return await lock_query(db, LockClass.RUN, statement) is not None
    return bool(await db.scalar(select(statement.exists())))


async def recover_room_progress(
    actor: OrgContext, run_id: UUID, owner_generation: int
) -> UUID | None:
    """Store no body. A new source and its recipient-scoped journal revision commit together."""
    if owner_generation <= 0:
        return None
    async with tenant_session(actor) as db:
        if not await _owner_is_running(db, actor, run_id, owner_generation):
            return None
        try:
            context = await room_context_for_run(db, run_id, actor=actor)
        except AppError as error:
            if error.status in (403, 404):
                return None
            raise
        source = await load_room_run_progress_source(
            db,
            run_id=run_id,
            assignment_id=context.assignment_id,
            owner_generation=owner_generation,
        )
        if source is None:
            return None
        policy = await read_room_text_policy(db, actor.tenant_id)
    # Inspection may contact the detector. Release the source connection before doing so.
    if await checked_room_progress_text(policy, source) is None:
        return None
    digests = progress_source_digest(
        actor,
        room_id=context.room_id,
        assignment_id=context.assignment_id,
        run_id=run_id,
        owner_generation=owner_generation,
        source=source,
        policy_version=policy.version,
    )
    digest_version, digest = digests.select(None)
    async with tenant_session(actor) as db:
        try:
            fresh = await room_context_for_run(db, run_id, actor=actor)
            if fresh != context:
                return None
            # The proof locks the room before the conversation and locally rechecks the original
            # requester, member period, roster, assignment and binding against its fresh preflight.
            await acquire_execution_proof(db, fresh)
        except AppError as error:
            if error.status in (403, 404):
                return None
            raise
        if not await _owner_is_running(db, actor, run_id, owner_generation, lock=True):
            return None
        await recheck_room_policy(db, actor.tenant_id, policy)
        # The native chunk must still reconstruct the same bytes after release inspection.
        # This read only replays checked local storage and re-resolves owner-held secrets.
        persisted = await load_room_run_progress_source(
            db,
            run_id=run_id,
            assignment_id=context.assignment_id,
            owner_generation=owner_generation,
            trace_id=source.trace_id,
            ordinal=source.ordinal,
            frame=source.frame,
        )
        if persisted != source:
            return None
        marker = RoomProgressSource
        latest = await db.scalar(
            select(marker)
            .where(
                marker.run_id == run_id,
                marker.owner_generation == owner_generation,
                marker.room_id == context.room_id,
                marker.assignment_id == context.assignment_id,
                marker.tenant_id == actor.tenant_id,
                marker.org_id == actor.org_id,
            )
            .order_by(marker.object_version.desc())
            .limit(1)
        )
        position = (source.ordinal, source.frame)
        if latest is not None:
            if latest.trace_id != source.trace_id or (latest.ordinal, latest.frame) > position:
                return None
            if (latest.ordinal, latest.frame) == position:
                return latest.id
        row = RoomProgressSource(
            id=uuid4(),
            room_id=context.room_id,
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            progress_id=latest.progress_id if latest is not None else uuid4(),
            request_id=context.request_id,
            assignment_id=context.assignment_id,
            member_period_id=context.member_period_id,
            run_id=run_id,
            conversation_id=context.conversation_id,
            trace_id=source.trace_id,
            ordinal=source.ordinal,
            frame=source.frame,
            owner_generation=owner_generation,
            object_version=latest.object_version + 1 if latest is not None else 1,
            source_policy_version=source.source_policy_version,
            policy_version=policy.version,
            policy_semantic_digest=room_policy_semantic_digest(policy),
            detector_version=policy.detector_version,
            digest_version=digest_version,
            prefix_digest=digest,
        )
        db.add(row)
        await db.flush()
        await append_event(
            db,
            context,
            room_id=context.room_id,
            origin_kind="progress",
            origin_id=row.progress_id,
            ordinal=row.ordinal,
            frame=row.frame,
            kind="progress.updated",
            policy_version=policy.version,
            audience="requester",
            recipient_user_id=actor.user_id,
            request_id=context.request_id,
            assignment_id=context.assignment_id,
            object_version=row.object_version,
        )
        await db.commit()
        return row.id
