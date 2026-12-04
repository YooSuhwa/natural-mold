"""Settle existing room work when rollout, membership or assignee authority changes."""

import logging
from uuid import UUID

from sqlalchemy import or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_actor import load_room_work_actor
from app.authz.service import AuthzService
from app.database import (
    SessionTenant,
    platform_session,
    session_org,
    session_tenant,
    tenant_session,
)
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.organization import Organization, Tenant
from app.models.room import Room
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services.room_work_budget import (
    DISPATCH_WAIT_BUDGET_REASONS,
    RoomBudgetExceeded,
    check_waiting_budget,
)
from app.services.room_work_stop import stop_assignment

logger = logging.getLogger(__name__)
_ACTIVE = ("queued", "running", "waiting")
_BATCH_SIZE = 32
_scan_after: UUID | None = None


async def lock_room_assignment_for_maintenance(
    db: AsyncSession, assignment_id: UUID
) -> tuple[RoomRequest, RoomAssignment] | None:
    """Lock metadata in the caller's company without depending on a still-active requester."""
    tenant_id = session_tenant(db)
    if tenant_id is None:
        return None
    route = select(
        RoomAssignment.tenant_id,
        RoomAssignment.org_id,
        RoomAssignment.room_id,
        RoomAssignment.request_id,
        RoomAssignment.task_id,
    ).where(
        RoomAssignment.tenant_id == tenant_id,
        RoomAssignment.id == assignment_id,
        RoomAssignment.is_current,
    )
    if (org_id := session_org(db)) is not None:
        route = route.where(RoomAssignment.org_id == org_id)
    ids = (await db.execute(route)).one_or_none()
    if ids is None:
        return None
    # Housekeeping takes the same parent order as a room command. It must still
    # close canceled work after its requester or organization loses access.
    # No execution proof or data key is issued in this transaction.
    await db.scalar(select(Tenant.id).where(Tenant.id == ids.tenant_id).with_for_update(read=True))
    await db.scalar(
        select(Organization.id)
        .where(Organization.id == ids.org_id, Organization.tenant_id == ids.tenant_id)
        .with_for_update(read=True)
    )
    await db.scalar(
        select(Room.id)
        .where(Room.id == ids.room_id, Room.org_id == ids.org_id, Room.tenant_id == ids.tenant_id)
        .with_for_update()
    )
    request = await db.scalar(
        select(RoomRequest)
        .where(RoomRequest.id == ids.request_id, RoomRequest.room_id == ids.room_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    await db.scalar(
        select(RoomTask.id)
        .where(RoomTask.id == ids.task_id, RoomTask.request_id == ids.request_id)
        .with_for_update()
    )
    assignment = await db.scalar(
        select(RoomAssignment)
        .where(
            RoomAssignment.id == assignment_id,
            RoomAssignment.task_id == ids.task_id,
            RoomAssignment.is_current,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if request is None or assignment is None:
        return None
    return request, assignment


async def _started_work(db: AsyncSession, assignment: RoomAssignment) -> bool:
    # A logical reservation and even an already-published physical job do not
    # authorize a fresh worker to start after rollout closes. A terminal run is
    # left to its physical observer, which may still have a completion to settle.
    status = await db.scalar(
        select(ConversationRun.status)
        .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
        .where(RoomAssignmentRun.assignment_id == assignment.id)
        .order_by(RoomAssignmentRun.request_run_number.desc())
        .limit(1)
    )
    return status in {"running", "canceling", "completed", "failed", "stale", "canceled"}


async def _restore_wait(db: AsyncSession, assignment: RoomAssignment) -> None:
    from app.approvals.room_waits import has_waiting_resume

    prior = assignment.hold_reason
    if prior is None or prior == "confirmed_retry":
        # Unknown-result retry opens another attempt through the durable human command.
        return
    ready = prior == "turn"
    if assignment.queue_priority > 0 and prior in {"turn", "approval", "question", "connection"}:
        # The preference alone is not a decision. An unrelated wait or a sealed
        # response from an earlier physical run cannot reopen this assignment.
        latest = (
            await db.execute(
                select(ConversationRun.id, ConversationRun.status)
                .join(RoomAssignmentRun, RoomAssignmentRun.run_id == ConversationRun.id)
                .where(RoomAssignmentRun.assignment_id == assignment.id)
                .order_by(RoomAssignmentRun.request_run_number.desc())
                .limit(1)
            )
        ).one_or_none()
        ready = (
            latest is not None
            and latest.status == "interrupted"
            and await has_waiting_resume(db, assignment.id, latest.id)
        )
        if not ready and prior == "turn":
            await fail_unlaunched_work(db, assignment, "room_resume_stale", rejected=True)
            return
    assignment.status = "queued" if ready else "waiting"
    assignment.wait_reason = "turn" if ready else prior
    assignment.hold_reason = None


async def fail_unlaunched_work(
    db: AsyncSession, assignment: RoomAssignment, reason: str, *, rejected: bool = False
) -> None:
    """Close a denied admission, preserving accepted receipts and ambiguous external effects."""
    pending_ids = list(
        await db.scalars(
            select(RoomDelivery.id).where(
                RoomDelivery.assignment_id == assignment.id, RoomDelivery.status == "pending"
            )
        )
    )
    result = await stop_assignment(db, assignment)
    if result == "stopping":
        # The physical observer may still hold a run/conversation lock; keep the
        # eventual outcome attached to this attempt until cleanup obtains that lock.
        assignment.hold_reason = "stop_rejection" if rejected else "stop_failure"
        assignment.outcome = reason
    elif result == "stopped":
        assignment.status = "rejected" if rejected else "failed"
        assignment.wait_reason = assignment.hold_reason = None
        assignment.outcome = reason
        if pending_ids:
            await db.execute(
                update(RoomDelivery)
                .where(RoomDelivery.id.in_(pending_ids), RoomDelivery.status == "canceled")
                .values(status="failed")
            )
    await db.flush()


async def _check_lifecycle(
    db: AsyncSession, request: RoomRequest, assignment: RoomAssignment, authz: AuthzService | None
) -> None:
    if assignment.hold_reason in {"stop_failure", "stop_rejection"} and assignment.outcome:
        await fail_unlaunched_work(
            db, assignment, assignment.outcome, rejected=assignment.hold_reason == "stop_rejection"
        )
        return
    if assignment.wait_reason == "stop" or assignment.hold_reason == "stop_cleanup":
        await stop_assignment(db, assignment)
        return
    if assignment.status not in _ACTIVE or assignment.wait_reason == "result_unknown":
        return
    actor = OrgContext(
        org_id=request.org_id, tenant_id=request.tenant_id, user_id=request.requester_user_id
    )
    try:
        state = await load_room_work_actor(
            db, actor, request.room_id, assignment.agent_id, authz or current_authz()
        )
        if (
            state.period.id != request.member_period_id
            or state.roster.id != assignment.room_agent_id
        ):
            raise room_not_found()
    except AppError as error:
        if error.status not in (403, 404):
            raise
        await stop_assignment(db, assignment)
        return
    if (
        state.room.archived_at is not None
        or state.room.work_generation != assignment.room_work_generation
    ):
        await stop_assignment(db, assignment)
        return
    if state.setting.value is not True:
        if assignment.wait_reason == "held" or (
            assignment.status == "running" and await _started_work(db, assignment)
        ):
            return
        assignment.hold_reason = assignment.wait_reason or "turn"
        assignment.status = "waiting"
        assignment.wait_reason = "held"
        return
    if assignment.wait_reason == "observe_interrupt":
        from app.services.room_assignment_interrupt import retry_room_interrupt

        await retry_room_interrupt(db, assignment)
        return
    if (
        assignment.wait_reason not in ("held", "budget")
        or assignment.hold_reason == "confirmed_retry"
    ):
        return
    from app.services.room_work import assignment_policy_current

    if not await assignment_policy_current(
        db, assignment, state.agent, requester_user_id=request.requester_user_id
    ):
        await stop_assignment(db, assignment)
    elif assignment.wait_reason == "held":
        await _restore_wait(db, assignment)
    elif (assignment.outcome or "").startswith("prelaunch_"):
        from app.services.room_input_denial import release_room_input_budget_hold

        await release_room_input_budget_hold(db, assignment)
    elif assignment.outcome in DISPATCH_WAIT_BUDGET_REASONS:
        # A physical budget denial has consumed its input. Only a dispatcher
        # that has not minted its input/run may yield this assignment to the queue.
        try:
            await check_waiting_budget(db, request, assignment_id=assignment.id)
        except RoomBudgetExceeded as error:
            if error.reason in DISPATCH_WAIT_BUDGET_REASONS:
                assignment.outcome = error.reason
            else:
                await fail_unlaunched_work(db, assignment, error.reason)
            return
        assignment.status = "queued"
        assignment.wait_reason = "turn"
        assignment.outcome = None


async def reconcile_room_assignment_lifecycle(
    db: AsyncSession, assignment_id: UUID, *, authz: AuthzService | None = None
) -> bool:
    """Apply one observation in the caller's fresh tenant transaction, without starting work."""
    target = await lock_room_assignment_for_maintenance(db, assignment_id)
    if target is None:
        return False
    request, assignment = target
    before = (assignment.status, assignment.wait_reason, assignment.hold_reason, assignment.outcome)
    await _check_lifecycle(db, request, assignment, authz)
    await db.flush()
    return before != (
        assignment.status,
        assignment.wait_reason,
        assignment.hold_reason,
        assignment.outcome,
    )


async def recover_room_assignment_lifecycle() -> None:
    """Discover routing IDs only and recheck each original requester in its own transaction."""
    global _scan_after  # noqa: PLW0603 - keyset cursor belongs to this scheduler leader
    candidates = (
        select(RoomAssignment.id, RoomAssignment.tenant_id)
        .where(
            RoomAssignment.is_current,
            or_(RoomAssignment.status.in_(_ACTIVE), RoomAssignment.hold_reason == "stop_cleanup"),
        )
        .order_by(RoomAssignment.id)
        .limit(_BATCH_SIZE)
    )
    if _scan_after is not None:
        candidates = candidates.where(RoomAssignment.id > _scan_after)
    async with platform_session("rooms.assignment_lifecycle") as listing:
        rows = (await listing.execute(candidates)).all()
    _scan_after = rows[-1].id if len(rows) == _BATCH_SIZE else None
    for assignment_id, tenant_id in rows:
        try:
            async with tenant_session(SessionTenant(tenant_id)) as db:
                await reconcile_room_assignment_lifecycle(db, assignment_id)
                await db.commit()
        except Exception as error:
            logger.warning(
                "Room lifecycle deferred assignment_id=%s error=%s",
                assignment_id,
                type(error).__name__,
            )
