"""Bind a requester's fresh instruction to its next attempt without mutating the root input."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room_journal import RoomCommandReceipt
from app.models.room_work import RoomAssignment, RoomRequest, RoomTask
from app.models.room_work_command import RoomWorkCommand
from app.services.room_work_command_scope import stale


async def rotation_supplement(
    db: AsyncSession,
    command: RoomWorkCommand,
    request: RoomRequest,
    task: RoomTask,
    previous: RoomAssignment | None,
) -> UUID | None:
    """Recheck the signed supplement, including the receipt that introduced a new one."""
    source_id = previous.supplement_id if previous and "handoff" not in command.snapshot else None
    if command.snapshot.get("input_version") is not None:
        # The requester explicitly selected the root message revision for this retry.
        source_id = None
    if command.operation == "followup":
        supplied = command.snapshot.get("supplement_id")
        if not isinstance(supplied, str) or previous is None:
            raise stale()
        try:
            source_id = UUID(supplied)
        except ValueError:
            raise stale() from None
    expected = str(source_id) if source_id is not None else None
    if command.snapshot.get("effective_supplement_id") != expected:
        raise stale()
    if source_id is None:
        return None

    from app.conversation_gate.room_supplements import read_room_supplement

    row = await read_room_supplement(db, request=request, task=task, supplement_id=source_id)
    if command.operation == "followup":
        if (
            previous is None
            or row.assignment_id != previous.id
            or row.placement != "next_attempt"
            or row.requester_user_id != request.requester_user_id
            or row.member_period_id != request.member_period_id
        ):
            raise stale()
        public = await db.scalar(
            select(RoomCommandReceipt.id).where(
                RoomCommandReceipt.id == row.receipt_id,
                RoomCommandReceipt.operation == "room_followup",
                RoomCommandReceipt.command_id == command.client_request_id,
                RoomCommandReceipt.actor_user_id == command.actor_user_id,
                RoomCommandReceipt.room_id == command.room_id,
                RoomCommandReceipt.member_period_id == row.member_period_id,
            )
        )
        if public is None:
            raise stale()
    return source_id


async def has_fresh_supplement(
    db: AsyncSession, request: RoomRequest, assignment: RoomAssignment
) -> bool:
    """Match the requester's queued input or the instruction that opened this attempt."""
    from app.models.room_supplement import RoomSupplement

    if assignment.requester_supplement_consumed:
        return False
    # Queued supplements can only be deposited before this assignment's native
    # delivery is accepted. The inbox verifies the ordered set again on claim.
    queued = (
        select(RoomSupplement.id)
        .join(RoomCommandReceipt, RoomCommandReceipt.id == RoomSupplement.receipt_id)
        .where(
            RoomSupplement.assignment_id == assignment.id,
            RoomSupplement.placement == "queued",
            RoomSupplement.task_id == assignment.task_id,
            RoomSupplement.request_id == request.id,
            RoomSupplement.room_id == request.room_id,
            RoomSupplement.requester_user_id == request.requester_user_id,
            RoomSupplement.member_period_id == request.member_period_id,
            RoomCommandReceipt.operation == "room_followup",
            RoomCommandReceipt.room_id == request.room_id,
            RoomCommandReceipt.actor_user_id == request.requester_user_id,
            RoomCommandReceipt.member_period_id == request.member_period_id,
        )
    )
    source = assignment.supplement_id
    if source is None:
        return bool(await db.scalar(select(queued.exists())))
    # Inheriting an earlier supplement on reassignment is not a new user input.
    # Only its own accepted follow-up command can authorize a fresh reset.
    matching_receipt = (
        select(RoomSupplement.id)
        .join(RoomCommandReceipt, RoomCommandReceipt.id == RoomSupplement.receipt_id)
        .where(
            RoomSupplement.id == source,
            RoomSupplement.assignment_id == RoomWorkCommand.expected_assignment_id,
            RoomSupplement.placement == "next_attempt",
            RoomSupplement.task_id == assignment.task_id,
            RoomSupplement.request_id == request.id,
            RoomSupplement.room_id == request.room_id,
            RoomSupplement.requester_user_id == request.requester_user_id,
            RoomSupplement.member_period_id == request.member_period_id,
            RoomCommandReceipt.operation == "room_followup",
            RoomCommandReceipt.command_id == RoomWorkCommand.client_request_id,
            RoomCommandReceipt.actor_user_id == request.requester_user_id,
            RoomCommandReceipt.member_period_id == request.member_period_id,
        )
        .correlate(RoomWorkCommand)
    )
    proof = (
        await db.execute(
            select(RoomWorkCommand, matching_receipt.exists(), queued.exists()).where(
                RoomWorkCommand.status == "applied",
                RoomWorkCommand.result_assignment_id == assignment.id,
                RoomWorkCommand.target_agent_id == assignment.agent_id,
                RoomWorkCommand.actor_user_id == request.requester_user_id,
                RoomWorkCommand.request_id == request.id,
                RoomWorkCommand.task_id == assignment.task_id,
                RoomWorkCommand.room_id == request.room_id,
            )
        )
    ).one_or_none()
    if proof is None:
        raise stale()
    command, has_receipt, has_queued = proof
    if command.snapshot.get("effective_supplement_id") != str(source):
        raise stale()
    if command.operation != "followup":
        return bool(has_queued)
    if not has_receipt or command.snapshot.get("supplement_id") != str(source):
        raise stale()
    return True
