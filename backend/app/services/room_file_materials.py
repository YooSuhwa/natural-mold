"""File selections belong to the immutable input revision used by an assignment."""

from collections.abc import Sequence
from typing import Literal, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import recheck_room_execution
from app.authz.service import AuthzService
from app.conversation_gate.room_instructions import earlier_turns
from app.exceptions import AppError
from app.models.room_file import RoomMessageFile, RoomMessageFileOutput
from app.models.room_work import RoomAssignment, RoomRequest
from app.services.room_file_publications import file_content, visible_file_ids

FileFormat = Literal["text", "markdown"]


async def authorize_message_files(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    file_version_ids: Sequence[UUID],
    authz: AuthzService | None = None,
) -> None:
    if len(file_version_ids) > 16 or len(set(file_version_ids)) != len(file_version_ids):
        raise AppError("ROOM_FILE_SELECTION_INVALID", "파일 선택을 확인해 주세요.", 422)
    required = set(file_version_ids)
    if required != await visible_file_ids(
        db, actor, room_id=room_id, version_ids=required, authz=authz
    ):
        raise room_not_found()


async def pin_message_files(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    message_id: UUID,
    message_version: int,
    file_version_ids: Sequence[UUID],
    authz: AuthzService | None = None,
) -> None:
    await authorize_message_files(
        db, actor, room_id=room_id, file_version_ids=file_version_ids, authz=authz
    )
    db.add_all(
        [
            RoomMessageFile(
                room_id=room_id,
                org_id=actor.org_id,
                tenant_id=actor.tenant_id,
                message_id=message_id,
                message_version=message_version,
                file_version_id=file_id,
            )
            for file_id in file_version_ids
        ]
    )
    await db.flush()


async def message_file_ids(
    db: AsyncSession, actor: OrgContext, *, room_id: UUID, message_id: UUID, message_version: int
) -> list[UUID]:
    return list(
        await db.scalars(
            select(RoomMessageFile.file_version_id)
            .where(
                RoomMessageFile.room_id == room_id,
                RoomMessageFile.org_id == actor.org_id,
                RoomMessageFile.tenant_id == actor.tenant_id,
                RoomMessageFile.message_id == message_id,
                RoomMessageFile.message_version == message_version,
            )
            .order_by(RoomMessageFile.file_version_id)
        )
    )


async def instruction_file_ids(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    org_id: UUID,
    room_id: UUID,
    instruction_version_id: UUID | None,
) -> tuple[UUID, ...]:
    if instruction_version_id is None:
        return ()
    from app.models.room_instruction_file import RoomInstructionFile

    return tuple(
        await db.scalars(
            select(RoomInstructionFile.file_version_id)
            .where(
                RoomInstructionFile.tenant_id == tenant_id,
                RoomInstructionFile.org_id == org_id,
                RoomInstructionFile.room_id == room_id,
                RoomInstructionFile.instruction_version_id == instruction_version_id,
            )
            .order_by(RoomInstructionFile.file_version_id)
        )
    )


async def visible_instruction_file_ids(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    instruction_version_id: UUID | None,
    authz: AuthzService | None = None,
) -> tuple[UUID, ...]:
    ids = await instruction_file_ids(
        db,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=room_id,
        instruction_version_id=instruction_version_id,
    )
    visible = await visible_file_ids(db, actor, room_id=room_id, version_ids=set(ids), authz=authz)
    return tuple(version for version in ids if version in visible)


async def pin_instruction_files(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    instruction_version_id: UUID,
    file_version_ids: Sequence[UUID],
    authz: AuthzService | None = None,
) -> None:
    from app.models.room_instruction_file import RoomInstructionFile

    await authorize_message_files(
        db, actor, room_id=room_id, file_version_ids=file_version_ids, authz=authz
    )
    db.add_all(
        [
            RoomInstructionFile(
                room_id=room_id,
                tenant_id=actor.tenant_id,
                org_id=actor.org_id,
                instruction_version_id=instruction_version_id,
                file_version_id=version,
            )
            for version in file_version_ids
        ]
    )
    await db.flush()


async def assignment_file_ids(
    db: AsyncSession,
    actor: OrgContext,
    *,
    assignment: RoomAssignment,
) -> tuple[UUID, ...]:
    if (assignment.org_id, assignment.tenant_id) != (actor.org_id, actor.tenant_id):
        raise room_not_found()
    ids = set(
        await instruction_file_ids(
            db,
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_id=assignment.room_id,
            instruction_version_id=assignment.instruction_version_id,
        )
    )
    if assignment.input_message_id is not None and assignment.input_version is not None:
        ids.update(
            await message_file_ids(
                db,
                actor,
                room_id=assignment.room_id,
                message_id=assignment.input_message_id,
                message_version=assignment.input_version,
            )
        )
    return tuple(sorted(ids))


async def authorize_assignment_materials(
    db: AsyncSession,
    actor: OrgContext,
    *,
    assignment: RoomAssignment,
    authz: AuthzService | None = None,
) -> None:
    ids = await assignment_file_ids(db, actor, assignment=assignment)
    await authorize_message_files(
        db, actor, room_id=assignment.room_id, file_version_ids=ids, authz=authz
    )


async def pin_assignment_files(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID,
    file_version_ids: Sequence[UUID],
    authz: AuthzService | None = None,
) -> None:
    assignment = await db.get(RoomAssignment, assignment_id)
    if assignment is None or (assignment.room_id, assignment.org_id, assignment.tenant_id) != (
        room_id,
        actor.org_id,
        actor.tenant_id,
    ):
        raise room_not_found()
    if assignment.input_message_id is None or assignment.input_version is None:
        raise room_not_found()
    refs = await message_file_ids(
        db,
        actor,
        room_id=room_id,
        message_id=assignment.input_message_id,
        message_version=assignment.input_version,
    )
    if refs != sorted(file_version_ids):
        raise room_not_found()
    await authorize_assignment_materials(db, actor, assignment=assignment, authz=authz)


async def earlier_turn_files(
    db: AsyncSession, context: RoomExecutionContext
) -> list[tuple[str, frozenset[UUID]]]:
    """The files of each earlier turn of this Room chat, with the id of its question."""
    from app.models.room_instruction_file import RoomInstructionFile

    turns = await earlier_turns(db, context)
    if not turns:
        return []
    chosen: dict[tuple[UUID | None, int | None], set[UUID]] = {}
    message, instruction = RoomMessageFile, RoomInstructionFile
    for message_id, version, file_id in await db.execute(
        select(message.message_id, message.message_version, message.file_version_id).where(
            message.room_id == context.room_id,
            message.org_id == context.org_id,
            message.tenant_id == context.tenant_id,
            message.message_id.in_({turn.input_message_id for turn, _ in turns}),
        )
    ):
        chosen.setdefault((message_id, version), set()).add(file_id)
    for version_id, file_id in await db.execute(
        select(instruction.instruction_version_id, instruction.file_version_id).where(
            instruction.room_id == context.room_id,
            instruction.org_id == context.org_id,
            instruction.tenant_id == context.tenant_id,
            instruction.instruction_version_id.in_(
                {turn.instruction_version_id for turn, _ in turns}
            ),
        )
    ):
        chosen.setdefault((version_id, None), set()).add(file_id)
    return [
        (
            question_id,
            frozenset().union(
                chosen.get((turn.input_message_id, turn.input_version), ()),
                chosen.get((turn.instruction_version_id, None), ()),
            ),
        )
        for turn, question_id in turns
    ]


async def read_assignment_file(
    db: AsyncSession, context: RoomExecutionContext, *, version_id: UUID
) -> tuple[str, bytes]:
    """A file of this turn or of an earlier one of the same Room chat."""
    await recheck_room_execution(db, context, before_tool=True)
    assignment = await db.get_one(RoomAssignment, context.assignment_id)
    ids = await assignment_file_ids(db, context, assignment=assignment)
    if version_id not in ids and not any(
        version_id in files for _, files in await earlier_turn_files(db, context)
    ):
        raise room_not_found()
    checked = await file_content(
        db, context, room_id=context.room_id, version_id=version_id, reference=True
    )
    await recheck_room_execution(db, context, before_tool=True)
    return checked.filename, checked.content


async def pin_file_output(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    message_id: UUID,
    message_version: int,
    result_file_format: FileFormat | None,
) -> None:
    if result_file_format is None:
        return
    if result_file_format not in ("text", "markdown"):
        raise AppError("ROOM_FILE_FORMAT_UNSUPPORTED", "지원하지 않는 파일 형식입니다.", 415)
    db.add(
        RoomMessageFileOutput(
            room_id=room_id,
            org_id=actor.org_id,
            tenant_id=actor.tenant_id,
            message_id=message_id,
            message_version=message_version,
            result_file_format=result_file_format,
        )
    )
    await db.flush()


async def message_file_output_format(
    db: AsyncSession, actor: OrgContext, *, room_id: UUID, message_id: UUID, message_version: int
) -> FileFormat | None:
    row = await db.scalar(
        select(RoomMessageFileOutput.result_file_format).where(
            RoomMessageFileOutput.room_id == room_id,
            RoomMessageFileOutput.org_id == actor.org_id,
            RoomMessageFileOutput.tenant_id == actor.tenant_id,
            RoomMessageFileOutput.message_id == message_id,
            RoomMessageFileOutput.message_version == message_version,
        )
    )
    return cast("FileFormat | None", row)


async def result_file_format_for_row(
    db: AsyncSession, *, assignment: RoomAssignment
) -> FileFormat | None:
    message_id, version = assignment.input_message_id, assignment.input_version
    request = await db.get(RoomRequest, assignment.request_id)
    if request and request.plan_state is not None:
        from app.schemas.room_collaboration import RoomCollaborationPlan
        from app.services.room_collaboration import planned_step

        step = await planned_step(db, request.id, assignment.id)
        if step:
            plan = RoomCollaborationPlan.model_validate((request.routing_verdict or {}).get("plan"))
            if plan.following and step != plan.following[-1]:
                return None
            message_id, version = request.message_id, request.input_version
    if message_id is None or version is None:
        return None
    row = await db.scalar(
        select(RoomMessageFileOutput.result_file_format).where(
            RoomMessageFileOutput.room_id == assignment.room_id,
            RoomMessageFileOutput.tenant_id == assignment.tenant_id,
            RoomMessageFileOutput.org_id == assignment.org_id,
            RoomMessageFileOutput.message_id == message_id,
            RoomMessageFileOutput.message_version == version,
        )
    )
    return cast("FileFormat | None", row)


async def result_file_format_for_assignment(
    db: AsyncSession, context: RoomExecutionContext
) -> FileFormat | None:
    await recheck_room_execution(db, context)
    return await result_file_format_for_row(
        db, assignment=await db.get_one(RoomAssignment, context.assignment_id)
    )


async def room_result_sources_public(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    message_id: UUID,
    message_version: int,
    instruction_version_id: UUID | None = None,
    authz: AuthzService | None = None,
) -> bool:
    ids = set(
        await message_file_ids(
            db, actor, room_id=room_id, message_id=message_id, message_version=message_version
        )
    )
    ids.update(
        await instruction_file_ids(
            db,
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_id=room_id,
            instruction_version_id=instruction_version_id,
        )
    )
    try:
        await authorize_message_files(
            db, actor, room_id=room_id, file_version_ids=sorted(ids), authz=authz
        )
    except AppError as error:
        if error.status in (403, 404):
            return False
        raise
    return True
