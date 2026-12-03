"""Resolve room approvals for the original requester and project only public links."""

from collections.abc import Collection, Sequence
from typing import Literal
from uuid import UUID

from psycopg import OperationalError as CheckpointError
from sqlalchemy import bindparam, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.approvals import service
from app.approvals.room_display import room_action_metadata
from app.approvals.room_product_tool_resume import product_wait_policy, verify_product_tool_slot
from app.approvals.room_recording import room_checkpoint_interrupts
from app.authz.org_context import OrgContext
from app.authz.room_execution_scope import room_context_for_approval
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, effective_setting
from app.models.approval_request import ApprovalRequest
from app.models.conversation import ROOM_SOURCE
from app.models.conversation_run import ConversationRun
from app.models.room import Room
from app.models.room_work import RoomAssignment
from app.schemas.approval import ApprovalView

_CLOCK_ARGS = service.args_digest({"action_requests": [{"name": "current_datetime", "args": {}}]})
type RoomApprovalTool = Literal["current_datetime", "naver_search_news"]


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


async def pending_room_approval_tool(
    db: AsyncSession,
    row: ApprovalRequest,
    viewer: OrgContext,
    *,
    authz: AuthzService | None = None,
) -> RoomApprovalTool | None:
    """Return a fixed tool label only to the current decider of a live, verified native slot."""
    if row.status != "pending" or row.run_id is None:
        return None
    context = await room_context_for_approval(
        db, row.id, actor=viewer, stage="decision", authz=authz
    )
    live_run = (
        select(ConversationRun)
        .join(ApprovalRequest, ApprovalRequest.run_id == ConversationRun.id)
        .join(RoomAssignment, RoomAssignment.id == ApprovalRequest.room_assignment_id)
        .join(Room, Room.id == RoomAssignment.room_id)
        .where(
            ApprovalRequest.id == row.id,
            ApprovalRequest.status == "pending",
            ApprovalRequest.decided_at.is_(None),
            ApprovalRequest.args_digest == row.args_digest,
            ApprovalRequest.expires_at > bindparam("visible_at"),
            RoomAssignment.id == context.assignment_id,
            RoomAssignment.request_id == context.request_id,
            RoomAssignment.wait_reason == "approval",
            RoomAssignment.hold_reason.is_(None),
            Room.archived_at.is_(None),
            ConversationRun.id == context.run_id,
            ConversationRun.interrupt_id == row.interrupt_id,
            private_scope_predicate(ConversationRun, viewer),
        )
    )
    run = await db.scalar(live_run.options(lazyload("*")), {"visible_at": service.now()})
    if run is None:
        return None
    try:
        policy = await product_wait_policy(db, context, run.id)
        if (
            policy is None
            or (await effective_setting(db, PROJECTS_ROOMS, viewer)).value is not True
        ):
            return None
        try:
            slots = await room_checkpoint_interrupts(db, run, context)
        except (CheckpointError, OSError, RuntimeError):
            # The independently authorized inbox card still has its ordinary opaque actions.
            return None
        if len(slots) != 1:
            return None
        await verify_product_tool_slot(db, context, row, slots[0], policy)
    except AppError:
        return None
    actions = service.approval_actions(slots[0].payload)
    if actions and len(actions) == 1:
        name = actions[0].get("name")
        if name == "current_datetime" or name == "naver_search_news":
            # Reading the checkpoint may outlast membership, a lease, or the pending decision.
            fresh = await room_context_for_approval(
                db, row.id, actor=viewer, stage="decision", authz=authz
            )
            if fresh == context and await db.scalar(
                live_run.with_only_columns(ConversationRun.id), {"visible_at": service.now()}
            ):
                return name
    return None


async def approval_views(
    db: AsyncSession, rows: Sequence[ApprovalRequest], *, viewer: OrgContext
) -> list[ApprovalView]:
    """Serialize rows already authorized by the inbox. A room exposes its assignment link."""
    locations = await room_approval_locations(
        db, [row.id for row in rows if row.room_assignment_id is not None]
    )
    # News queries vary. Filter by the physical run's pin before opening a checkpoint
    # for each item in the inbox. This marker by itself never authorizes a label.
    other_runs = {
        row.run_id
        for row in rows
        if row.id in locations and row.status == "pending" and row.args_digest != _CLOCK_ARGS
    }
    news_runs = (
        set(
            await db.scalars(
                select(ConversationRun.id).where(
                    ConversationRun.id.in_(other_runs),
                    private_scope_predicate(ConversationRun, viewer),
                    ConversationRun.metadata_json["room_connection_tool_id"]
                    .as_string()
                    .is_not(None),
                )
            )
        )
        if other_runs
        else set()
    )
    views: list[ApprovalView] = []
    for row in rows:
        view = ApprovalView.model_validate(row)
        if row.source == ROOM_SOURCE or row.room_assignment_id is not None:
            location = locations.get(row.id)
            if location is None:
                continue
            actions = [room_action_metadata(action.allowed_decisions) for action in view.actions]
            try:
                if row.args_digest == _CLOCK_ARGS or row.run_id in news_runs:
                    tool = await pending_room_approval_tool(db, row, viewer)
                    if tool is not None:
                        actions = [{**room_action_metadata(("approve", "reject")), "name": tool}]
            except AppError:
                # The original requester must still be able to view this Room approval.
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
                actions=actions,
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
