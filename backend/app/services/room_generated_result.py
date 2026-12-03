"""Save an explicitly requested file made from an immutable Room worker answer."""

from __future__ import annotations

import time
from typing import TYPE_CHECKING, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.conversation_gate.room_files import RoomFileScope, inspect_room_file
from app.conversation_gate.room_text import read_room_publication_policy
from app.database import tenant_session
from app.exceptions import AppError
from app.jobs import registry, service
from app.models.job import Job
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomRequest

if TYPE_CHECKING:
    from app.authz.org_context import OrgContext
    from app.jobs.context import JobContext

FILE_RESULT_JOB: Final = "room.result_file@v1"
_NAMES: Final = {"text": ("result.txt", "text/plain"), "markdown": ("result.md", "text/markdown")}


async def enqueue_requested_result_file(
    db: AsyncSession, actor: OrgContext, *, result: RoomAssignmentResult, assignment: RoomAssignment
) -> None:
    from app.services.room_file_materials import result_file_format_for_row

    if (
        actor.tenant_id,
        actor.org_id,
        assignment.room_id,
        assignment.id,
        assignment.request_id,
    ) != (result.tenant_id, result.org_id, result.room_id, result.assignment_id, result.request_id):
        raise ValueError("Mismatched Room result source")
    if await result_file_format_for_row(db, assignment=assignment) is None:
        return
    await service.enqueue(
        db,
        actor,
        service.EnqueueRequest(
            type=FILE_RESULT_JOB,
            resource_id=str(result.id),
            idempotency_key=str(result.id),
            payload={},
        ),
        actor_id=None,
    )


async def _run(context: JobContext) -> dict[str, bool]:
    from app.services.room_file_candidates import record_result_candidate
    from app.services.room_file_materials import (
        authorize_assignment_materials,
        result_file_format_for_row,
    )
    from app.services.room_result_projection import authorize_result_preview

    context.check_canceled()
    async with context.session() as db:
        ref = await db.scalar(
            select(Job.resource_id).where(
                Job.id == context.job_id,
                Job.tenant_id == context.tenant_id,
                Job.org_id == context.org_id,
                Job.type == FILE_RESULT_JOB,
                Job.actor_id.is_(None),
            )
        )
        result = (
            await db.scalar(
                select(RoomAssignmentResult).where(
                    RoomAssignmentResult.id == UUID(ref),
                    RoomAssignmentResult.tenant_id == context.tenant_id,
                    RoomAssignmentResult.org_id == context.org_id,
                )
            )
            if ref
            else None
        )
        if result is None:
            return {"saved": False}
        assignment = await db.get_one(RoomAssignment, result.assignment_id)
        request = await db.get_one(RoomRequest, result.request_id)
        format_ = await result_file_format_for_row(db, assignment=assignment)
        if format_ not in _NAMES:
            return {"saved": False}
        source = PrivateResourceActor(request.requester_user_id, result.org_id, result.tenant_id)
        try:
            actor = await resolve_private_actor(db, source)
            await authorize_result_preview(db, actor, result.room_id, assignment.id, result.id)
            await authorize_assignment_materials(db, actor, assignment=assignment)
        except AppError as exc:
            if exc.status not in (403, 404):
                raise
            return {"saved": False}
        policy = await read_room_publication_policy(db, actor.tenant_id)
        filename, media_type = _NAMES[format_]
        content = result.body.encode()
        scope = RoomFileScope(
            actor.tenant_id, result.room_id, actor.user_id, "generate", assignment.id
        )
        result_id = result.id
    try:
        checked = await inspect_room_file(
            policy,
            scope=scope,
            filename=filename,
            media_type=media_type,
            content=content,
            direction="egress",
        )
        context.check_canceled()
        if not context.owns_lease(time.monotonic()):
            raise registry.JobDeferred
        async with tenant_session(actor) as db:
            await record_result_candidate(db, actor, result_id=result_id, checked=checked)
    except AppError as exc:
        if exc.status in (403, 404, 422):
            return {"saved": False}
        raise
    return {"saved": True}


def register_jobs() -> None:
    if registry.get(FILE_RESULT_JOB) is None:
        registry.register(registry.JobType(FILE_RESULT_JOB, _run))
