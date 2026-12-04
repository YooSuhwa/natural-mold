"""Project the terminal state of the current physical run onto its room assignment."""

from uuid import UUID

from sqlalchemy import inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.database import room_run_projection_tenant, session_tenant
from app.models.conversation_run import (
    RUN_TERMINAL_STATUSES,
    ConversationRun,
    ConversationRunToolReceipt,
)
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.services.room_work_stop import finish_requested_stop

_PRESTART_DENIALS = frozenset(
    {
        "authority_revoked",
        "permission_revoked",
        "forbidden",
        "permission_required",
        "queue_user_unavailable",
        "agent_archived",
        "organization_archived",
        "tenant_suspended",
        "ROOM_NOT_FOUND",
        "room_execution_unavailable",
    }
)
# Some cleanup paths load only the columns needed to finish an ordinary run.
_TERMINAL_FIELDS = frozenset(
    {
        "started_at",
        "owner_generation",
        "cancel_requested_at",
        "cancellation_acknowledged_at",
        "worker_instance_id",
        "cancel_reason",
        "error_code",
        "is_active",
        "interrupt_id",
        "conversation_id",
        "org_id",
        "tenant_id",
        "user_id",
        "agent_id",
    }
)


async def _unconfirmed_effect(db: AsyncSession, run: ConversationRun) -> bool:
    return bool(
        await db.scalar(
            select(
                select(ConversationRunToolReceipt.run_id)
                .where(
                    ConversationRunToolReceipt.run_id == run.id,
                    ConversationRunToolReceipt.effect_kind != "read",
                    ConversationRunToolReceipt.status == "started",
                )
                .exists()
            )
        )
    )


async def _project(
    db: AsyncSession,
    assignment: RoomAssignment,
    run: ConversationRun,
    *,
    previous_status: str,
    stop_code: str | None,
) -> None:
    from app.agent_runtime.run_error_codes import ROOM_BUDGET_RUN_CODES

    if assignment.wait_reason == "stop":
        await finish_requested_stop(db, assignment, run)
        return
    if assignment.wait_reason is not None or assignment.hold_reason is not None:
        return
    unmatched_cancel = run.cancel_requested_at is not None and (
        run.cancellation_acknowledged_at is None
    )
    # A lost unjournaled owner may have dispatched even when it wrote no receipt.
    lost_owner = run.status == "stale" and previous_status != "queued" and run.owner_generation == 0
    if (
        unmatched_cancel
        or lost_owner
        or run.error_code in {"recovery_effect_unconfirmed", "prepared_run_lease_missing"}
        or await _unconfirmed_effect(db, run)
    ):
        assignment.status = "waiting"
        assignment.wait_reason = "result_unknown"
        assignment.outcome = "effect_unconfirmed"
    elif run.status == "interrupted":
        from app.services.room_assignment_interrupt import park_room_interrupt

        await park_room_interrupt(db, assignment, run)
    elif (
        stop_code == "quota_exceeded"
        and (run.status == "completed" or run.error_code == "quota_exceeded")
    ) or run.error_code in ROOM_BUDGET_RUN_CODES:
        assignment.status = "waiting"
        assignment.wait_reason = "budget"
        assignment.outcome = stop_code or run.error_code
    elif (previous_status == "queued" and run.error_code in _PRESTART_DENIALS) or (
        run.cancel_reason == "authority_revoked" and run.started_at is None
    ):
        assignment.status = "rejected"
        assignment.outcome = "authority_revoked"
    elif run.status in {"completed", "canceled"}:
        assignment.status = run.status
        assignment.outcome = (
            "emergency_stop" if run.cancel_reason == "emergency_stop" else run.status
        )
    else:
        assignment.status = "failed"
        assignment.outcome = "stale_heartbeat" if run.status == "stale" else "run_failed"


async def observe_room_run(db: AsyncSession, run: ConversationRun, *, previous_status: str) -> None:
    """Runs are locked by the caller. Admission already holds the slot through cancellation."""
    if run.status not in RUN_TERMINAL_STATUSES:
        return
    physical = RoomAssignmentRun
    tenant_id = await db.scalar(select(physical.tenant_id).where(physical.run_id == run.id))
    if not isinstance(tenant_id, UUID) or session_tenant(db) not in {None, tenant_id}:
        return
    async with room_run_projection_tenant(db, tenant_id):
        # Consume the actual persisted terminal status once, including a historical attempt.
        # The same interrupted run may be replayed after its decision has reclaimed the
        # assignment slot and before the new physical resume has been registered.
        claimed = await db.scalar(
            update(physical)
            .where(
                physical.run_id == run.id,
                physical.tenant_id == tenant_id,
                physical.observed_status.is_(None),
                select(ConversationRun.id)
                .where(
                    ConversationRun.id == physical.run_id,
                    ConversationRun.status == run.status,
                    ConversationRun.is_active.is_(False),
                )
                .exists(),
            )
            .values(observed_status=run.status)
            .returning(physical.assignment_id)
        )
        if claimed is None:
            return
        from app.services.room_followup_held import mark_linked_held_review
        from app.services.room_followup_review import mark_followup_review

        await mark_followup_review(
            db, assignment_id=claimed, source_run_id=run.id, placement="running"
        )
        await mark_linked_held_review(db, delivery_run_id=run.id)
        later = aliased(physical)
        current = await db.execute(
            select(RoomAssignment, physical.stop_code)
            .join(physical, physical.assignment_id == RoomAssignment.id)
            .where(
                physical.run_id == run.id,
                physical.tenant_id == tenant_id,
                RoomAssignment.binding_id == physical.binding_id,
                RoomAssignment.is_current,
                RoomAssignment.status == "running",
                ~select(later.id)
                .where(
                    later.assignment_id == physical.assignment_id,
                    later.request_run_number > physical.request_run_number,
                )
                .exists(),
            )
            .with_for_update(of=RoomAssignment)
            .execution_options(populate_existing=True)
        )
        row = current.one_or_none()
        if row is None:
            return
        missing = _TERMINAL_FIELDS.intersection(inspect(run).unloaded)
        if missing:
            await db.refresh(run, attribute_names=list(missing))
        await _project(db, row[0], run, previous_status=previous_status, stop_code=row.stop_code)
        await db.flush()
