"""Restore the immutable, admitted instruction version captured by a room assignment."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_context import RoomExecutionContext
from app.conversation_gate.admission_versions import recheck_policy_dependencies
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import RoomTextScope, verify_room_text_digest
from app.models.room import RoomInstructionVersion
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work import RoomAssignment, RoomRequest


def verify_room_instruction(
    row: RoomInstructionVersion,
    receipt: RoomCommandReceipt,
    *,
    file_version_ids: tuple[UUID, ...] = (),
) -> None:
    """Verify the original admission. The caller checks current read authority separately."""
    if (
        receipt.operation != "room_instructions"
        or receipt.result != {"version": row.version}
        or row.created_by not in (None, receipt.actor_user_id)
        or (row.receipt_id, row.room_id, row.org_id, row.tenant_id)
        != (receipt.id, receipt.room_id, receipt.org_id, receipt.tenant_id)
        or receipt.member_period_id is None
        or not row.body_digest
        or not row.policy_semantic_digest
        or not row.detector_version
        or not row.policy_version
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    scope = RoomTextScope(
        tenant_id=row.tenant_id,
        org_id=row.org_id,
        room_id=row.room_id,
        actor_user_id=receipt.actor_user_id,
        member_period_id=receipt.member_period_id,
        command_id=receipt.command_id,
        command_digest=receipt.request_digest,
        operation="instructions",
        target_id=row.id,
        target_version=row.version,
        audience="room",
        instruction_file_version_ids=file_version_ids,
    )
    verify_room_text_digest(
        scope,
        text=row.body,
        policy_version=row.policy_version,
        semantic_digest=row.policy_semantic_digest,
        detector=row.detector_version,
        digest=row.body_digest,
    )


async def _approved_version(
    db: AsyncSession,
    tenant_id: UUID,
    org_id: UUID,
    room_id: UUID,
    version_id: UUID,
    *,
    lock_policy: bool = False,
) -> RoomInstructionVersion:
    row = RoomInstructionVersion
    receipt = RoomCommandReceipt
    pair = (
        (
            await db.execute(
                select(row, receipt)
                .join(receipt, receipt.id == row.receipt_id)
                .where(
                    row.id == version_id,
                    row.room_id == room_id,
                    row.org_id == org_id,
                    row.tenant_id == tenant_id,
                )
                .execution_options(populate_existing=True)
            )
        )
        .tuples()
        .one_or_none()
    )
    if pair is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    version, admitted = pair
    policy = await read_room_publication_policy(db, tenant_id)
    if version.policy_semantic_digest != room_policy_semantic_digest(policy):
        raise GateRejected(GateReason.STALE_POLICY)
    if lock_policy:
        await recheck_policy_dependencies(db, policy)
    from app.services.room_file_materials import instruction_file_ids

    files = await instruction_file_ids(
        db, tenant_id=tenant_id, org_id=org_id, room_id=room_id, instruction_version_id=version.id
    )
    verify_room_instruction(version, admitted, file_version_ids=files)
    return version


async def current_instruction_pin(db: AsyncSession, request: RoomRequest) -> UUID | None:
    """Room mutation and admission serialize on the same room command lock."""
    row = RoomInstructionVersion
    current_id = await db.scalar(
        select(row.id)
        .where(
            row.room_id == request.room_id,
            row.org_id == request.org_id,
            row.tenant_id == request.tenant_id,
        )
        .order_by(row.version.desc())
        .limit(1)
    )
    if current_id is not None:
        await _approved_version(
            db, request.tenant_id, request.org_id, request.room_id, current_id, lock_policy=True
        )
    return current_id


async def check_instruction_pin(
    db: AsyncSession, assignment: RoomAssignment, *, lock_policy: bool
) -> None:
    if assignment.instruction_version_id is not None:
        await _approved_version(
            db,
            assignment.tenant_id,
            assignment.org_id,
            assignment.room_id,
            assignment.instruction_version_id,
            lock_policy=lock_policy,
        )


async def read_run_instructions(db: AsyncSession, context: RoomExecutionContext) -> str | None:
    from app.services.room_collaboration import planned_step

    step = await planned_step(db, context.request_id, context.assignment_id)
    instruction = None
    if step:
        directions = {
            "opinion": "Give your own individual opinion.",
            "investigate": "Investigate the evidence and report your findings.",
            "draft": "Write the requested draft.",
            "review": "Review the selected materials and return the reviewed result.",
            "aggregate": "Synthesize the selected materials into one final result.",
        }
        instruction = (
            "This assignment is one step of the requester's Room plan. " + directions[step.purpose]
        )
    if context.instruction_version_id is None:
        return instruction
    from app.authz.room_execution_scope import recheck_room_execution

    await recheck_room_execution(db, context)
    version = await _approved_version(
        db, context.tenant_id, context.org_id, context.room_id, context.instruction_version_id
    )
    return "\n\n".join(filter(None, (version.body, instruction)))
