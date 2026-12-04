"""Record why an accepted room input could not start, after rolling back its claim."""

from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_scope import room_context_for_input
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.database import session_tenant
from app.exceptions import AppError
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery
from app.services.room_work_budget import (
    DISPATCH_WAIT_BUDGET_REASONS,
    RoomBudgetExceeded,
    check_waiting_budget,
)
from app.services.room_work_lifecycle import (
    fail_unlaunched_work,
    lock_room_assignment_for_maintenance,
    reconcile_room_assignment_lifecycle,
)
from app.tenancy.limits import Subject, UsageLimits

_REJECTIONS = {
    "AGENT_ARCHIVED",
    "agent_not_ready",
    "agent_emergency_stopped",
    "ROOM_RUN_INPUT_MISMATCH",
    "ROOM_ASSIGNMENT_CHANGED",
    "ROOM_ASSIGNMENT_POLICY_CHANGED",
    "ROOM_POLICY_CHANGED",
}
_HARD_BUDGET_REASONS = {
    "run_limit",
    "elapsed",
    "auto_streak",
    "auto_spend",
    "request_spend",
}


def _pending_inputs(tenant_id: UUID) -> Select[tuple[UUID]]:
    # An accepted receipt survives retries and cancellation. Its matching pending input
    # and the absence of an active physical run prove the lane can still be handed back.
    active = (
        select(RoomAssignmentRun.id)
        .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
        .where(RoomAssignmentRun.assignment_id == RoomAssignment.id, ConversationRun.is_active)
        .correlate(RoomAssignment)
        .exists()
    )
    return (
        select(ConversationRunInput.id)
        .select_from(RoomAssignment)
        .join(RoomDelivery, RoomDelivery.assignment_id == RoomAssignment.id)
        .join(ConversationRunInput, ConversationRunInput.id == RoomDelivery.input_id)
        .where(
            RoomAssignment.tenant_id == tenant_id,
            RoomAssignment.is_current,
            RoomDelivery.tenant_id == tenant_id,
            RoomDelivery.binding_id == RoomAssignment.binding_id,
            RoomDelivery.status == "accepted",
            RoomDelivery.conversation_id == ConversationRunInput.conversation_id,
            ConversationRunInput.run_id.is_(None),
            ConversationRunInput.status == "pending",
            ~active,
        )
    )


def _denial(error: AppError | HTTPException) -> tuple[str, str]:
    """Only server-defined reasons can become visible assignment state."""
    if isinstance(error, RoomBudgetExceeded):
        if error.reason in DISPATCH_WAIT_BUDGET_REASONS:
            return "waiting", error.reason
        if error.reason in _HARD_BUDGET_REASONS:
            return "failed", error.reason
        raise error
    if isinstance(error, GateRejected):
        # The original admission was pinned at its first write. A retry cannot repin it.
        if error.reason == GateReason.STALE_POLICY or error.status == 422:
            return "rejected", error.reason.name.lower()
        return "queued", error.reason.name.lower()

    status = error.status if isinstance(error, AppError) else error.status_code
    if status in {403, 404}:
        return "recheck", ""
    if isinstance(error, AppError):
        code = error.code
        details = error.details
    else:
        details = error.detail if isinstance(error.detail, dict) else None
        code = details.get("code") if details else None
    if status == 429:
        kind = details.get("kind") if details else None
        if kind in ("monthly_spend", "weekly_spend"):
            return "waiting", str(kind)
        return "queued", str(kind) if kind in ("rate", "concurrent_runs") else "quota_exceeded"
    if status == 503:
        return "queued", "authz_unavailable" if code == "authz_unavailable" else "unavailable"
    if isinstance(code, str) and code in _REJECTIONS:
        return "rejected", code.lower()
    raise error


def _queue(assignment: RoomAssignment, outcome: str | None) -> None:
    assignment.status = "queued"
    assignment.wait_reason = "turn"
    assignment.hold_reason = None
    assignment.outcome = outcome
    assignment.queued_at = datetime.now(UTC)


async def settle_room_queue_denial(
    db: AsyncSession, input_id: UUID, error: AppError | HTTPException
) -> None:
    tenant_id = session_tenant(db)
    if tenant_id is None:
        return
    candidate = _pending_inputs(tenant_id).where(
        ConversationRunInput.id == input_id,
        RoomAssignment.status == "running",
        RoomAssignment.wait_reason.is_(None),
        RoomAssignment.hold_reason.is_(None),
    )
    assignment_id = await db.scalar(candidate.with_only_columns(RoomAssignment.id))
    if assignment_id is None:
        return
    target = await lock_room_assignment_for_maintenance(db, assignment_id)
    if target is None or await db.scalar(candidate) is None:
        return
    _, assignment = target
    state, reason = _denial(error)
    if state == "recheck":
        # The authority or binding may have changed during the failed transaction.
        # Recheck this input under the same room lock as a new claim.
        try:
            await room_context_for_input(db, input_id)
        except (HTTPException, AppError) as current:
            state, reason = _denial(current)
            if state == "recheck":
                if not settings.projects_rooms_enabled or (
                    isinstance(current, AppError) and current.code == "ROOM_READ_ONLY"
                ):
                    await reconcile_room_assignment_lifecycle(db, assignment.id)
                    return
                state, reason = "rejected", "admission_denied"
        else:
            state, reason = "queued", "authority_recheck"
    outcome = f"prelaunch_{reason}"
    if state == "queued":
        _queue(assignment, outcome)
        return
    if state == "waiting":
        assignment.status = "waiting"
        assignment.wait_reason = "budget"
        assignment.outcome = outcome
        return
    await fail_unlaunched_work(db, assignment, outcome, rejected=state == "rejected")


async def release_room_input_budget_hold(db: AsyncSession, assignment: RoomAssignment) -> bool:
    """Recheck a prelaunch hold under the lifecycle reconciler's authorized room lock."""
    if (
        assignment.tenant_id != session_tenant(db)
        or assignment.status != "waiting"
        or assignment.wait_reason != "budget"
        or not (assignment.outcome or "").startswith("prelaunch_")
    ):
        return False
    sources = await db.scalars(
        _pending_inputs(assignment.tenant_id)
        .where(RoomAssignment.id == assignment.id)
        .with_only_columns(ConversationRunInput.source)
        .distinct()
    )
    pending = sources.all()
    if not pending:
        return False
    request = await db.get_one(RoomRequest, assignment.request_id)
    subject = Subject(
        request.tenant_id, request.org_id, request.requester_user_id, assignment.agent_id
    )
    try:
        for source in pending:
            await check_waiting_budget(
                db, request, assignment_id=assignment.id, input_source=source
            )
    except RoomBudgetExceeded as error:
        state, reason = _denial(error)
        outcome = f"prelaunch_{reason}"
        if state == "failed":
            await fail_unlaunched_work(db, assignment, outcome)
        else:
            assignment.outcome = outcome
        return False
    blocked = next(
        (state for state in await UsageLimits.states(db, subject) if state.exceeded), None
    )
    if blocked is not None:
        assignment.outcome = f"prelaunch_{blocked.spend_kind}"
        return False
    _queue(assignment, None)
    return True
