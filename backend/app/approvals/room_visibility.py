"""Resolve room approvals for the original requester and project only public links."""

from collections.abc import Collection, Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.approvals.room_display import room_action_metadata
from app.authz.org_context import OrgContext
from app.authz.room_execution_scope import room_context_for_approval
from app.exceptions import AppError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE
from app.models.room_work import RoomAssignment
from app.schemas.approval import ApprovalView


async def authorized_room_approval_ids(
    db: AsyncSession,
    context: OrgContext,
    request_ids: Collection[UUID] | None = None,
    *,
    pending: bool | None = None,
) -> set[UUID]:
    """A pending item needs its exact live interrupt; history retains the original binding."""
    if request_ids is not None and not request_ids:
        return set()
    query = select(ApprovalRequest.id, ApprovalRequest.status).where(
        ApprovalRequest.kind == "tool",
        ApprovalRequest.source == ROOM_SOURCE,
        ApprovalRequest.room_assignment_id.is_not(None),
        ApprovalRequest.tenant_id == context.tenant_id,
        ApprovalRequest.org_id == context.org_id,
        ApprovalRequest.requester_user_id == context.user_id,
        ApprovalRequest.subject_user_id == context.user_id,
        ApprovalRequest.decider_user_id == context.user_id,
    )
    if pending is not None:
        query = query.where(
            ApprovalRequest.status == "pending" if pending else ApprovalRequest.status != "pending"
        )
    if request_ids is not None:
        query = query.where(ApprovalRequest.id.in_(request_ids))
    visible: set[UUID] = set()
    for approval_id, status in (await db.execute(query)).tuples():
        try:
            await room_context_for_approval(
                db,
                approval_id,
                actor=context,
                stage="decision" if status == "pending" else "history",
            )
        except AppError as exc:
            if exc.status not in (403, 404):
                raise
        else:
            visible.add(approval_id)
    return visible


async def room_approval_is_current(
    db: AsyncSession, row: ApprovalRequest, context: OrgContext
) -> bool:
    return row.id in await authorized_room_approval_ids(db, context, [row.id])


async def room_approval_locations(
    db: AsyncSession, request_ids: Collection[UUID]
) -> dict[UUID, tuple[UUID, UUID]]:
    """The public destinations of already authorized, durable room requests."""
    if not request_ids:
        return {}
    result = await db.execute(
        select(ApprovalRequest.id, RoomAssignment.room_id, RoomAssignment.id)
        .join(RoomAssignment, RoomAssignment.id == ApprovalRequest.room_assignment_id)
        .where(ApprovalRequest.id.in_(request_ids), ApprovalRequest.source == ROOM_SOURCE)
    )
    return {
        approval_id: (room_id, assignment_id)
        for approval_id, room_id, assignment_id in result.tuples()
    }


async def approval_views(db: AsyncSession, rows: Sequence[ApprovalRequest]) -> list[ApprovalView]:
    """Serialize rows already authorized by the inbox. A room exposes its assignment link."""
    locations = await room_approval_locations(
        db, [row.id for row in rows if row.room_assignment_id is not None]
    )
    views: list[ApprovalView] = []
    for row in rows:
        view = ApprovalView.model_validate(row)
        if row.source == ROOM_SOURCE or row.room_assignment_id is not None:
            location = locations.get(row.id)
            if location is None:
                continue
            # Tool arguments can contain a path such as /conversations/<hidden id>/file.
            # Apply the existing value masker to dictionary keys as well as display values.
            internal = {
                value
                for ref in (row.conversation_id, row.run_id, row.resumed_run_id)
                if ref is not None
                for value in (str(ref), ref.hex, str(ref).upper(), ref.hex.upper())
            }
            fields = view.model_dump()
            fields.update(
                conversation_id=None,
                room_id=location[0],
                assignment_id=location[1],
                actions=[room_action_metadata(action.allowed_decisions) for action in view.actions],
                workflow_run_id=None,
                resource_id=None,
                resource_type=None,
                trigger_id=None,
            )
            view = ApprovalView.model_validate(
                redact_protocol_data("input", fields, redact_memory=False, secret_values=internal)
            )
        views.append(view)
    return views
