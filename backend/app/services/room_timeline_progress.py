"""Expose an admitted running prefix only to the requester inside its assignment detail."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.conversation_gate.stream_text import allows_progressive_text
from app.exceptions import AppError
from app.models.room_journal import RoomEvent
from app.services.room_timeline_scope import RoomTimelineScope
from app.services.room_timeline_work_scope import assignment_detail_authority, timeline_work_source

if TYPE_CHECKING:
    from app.schemas.room_timeline import RoomTimelineProgress


async def project_room_progress(
    db: AsyncSession, actor: OrgContext, scope: RoomTimelineScope, event: RoomEvent
) -> RoomTimelineProgress | None:
    scope.require_actor(actor)
    assignment_id = scope.assignment_id
    if (
        assignment_id is None
        or (event.org_id, event.tenant_id, event.room_id)
        != (actor.org_id, actor.tenant_id, scope.room_id)
        or event.kind != "progress.updated"
        or event.origin_kind != "progress"
        or event.audience != "requester"
        or event.recipient_user_id != actor.user_id
        or event.assignment_id != assignment_id
        or event.request_id is None
        or not scope.policy.matches_ingress_read(scope.policy.version)
        or not allows_progressive_text(scope.policy)
    ):
        return None
    # The journal carries no text and never authenticates a source on its own.
    try:
        source = await timeline_work_source(
            db, actor, scope.room_id, assignment_id, scope.authz, scope.policy
        )
        if (
            source.request.id != event.request_id
            or source.request.requester_user_id != actor.user_id
            or source.request.member_period_id != scope.period_id
            or source.period_id != scope.period_id
            or not source.attempt.is_current
            or source.attempt.status != "running"
        ):
            return None
        await assignment_detail_authority(
            db, actor, source.attempt, source.request, source.period_id, scope.authz
        )
        from app.services.room_progress_projection import read_approved_room_progress

        approved = await read_approved_room_progress(
            db,
            actor,
            assignment_id,
            event,
            scope.policy,
            authz=scope.authz,
        )
    except AppError as exc:
        if exc.status in (403, 404, 409, 422):
            return None
        raise
    if (
        approved is None
        or not approved.body
        or (approved.id, approved.assignment_id, approved.request_id, approved.version)
        != (event.origin_id, assignment_id, event.request_id, event.object_version)
    ):
        return None
    from app.schemas.room_timeline import RoomTimelineProgress

    return RoomTimelineProgress(
        id=approved.id, assignment_id=assignment_id, version=approved.version, text=approved.body
    )
