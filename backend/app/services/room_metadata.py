"""Protect room settings before first storage and version them in the command transaction."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_instructions import verify_room_instruction
from app.conversation_gate.room_text import (
    AdmittedRoomText,
    RoomTextScope,
    admitted_room_text,
    admitted_room_text_digest,
    inspect_room_text,
    read_room_text_policy,
)
from app.exceptions import ConflictError
from app.models.room import Room, RoomInstructionVersion
from app.models.room_journal import RoomCommandReceipt
from app.schemas.room_metadata_commands import RoomInstructionsCommand, RoomSettingCommand
from app.services.room_audit import record_room_event
from app.services.room_file_materials import (
    authorize_message_files,
    instruction_file_ids,
    pin_instruction_files,
)
from app.services.room_journal import append_event
from app.services.rooms import require_writable


async def _authorize(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID
) -> tuple[Room, UUID]:
    room = await authorize_room(db, actor, room_id, "can_edit_room", authz=authz)
    period = await db.scalar(
        room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))
    )
    if period is None:
        raise room_not_found()
    return room, period


async def authorize_room_metadata(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomSettingCommand,
) -> UUID:
    _, period = await _authorize(db, actor, authz, room_id)
    if isinstance(command, RoomInstructionsCommand):
        # An earlier receipt may refer to a version whose files were withdrawn since admission.
        prior = (
            (
                await db.execute(
                    select(RoomInstructionVersion, RoomCommandReceipt)
                    .join(
                        RoomCommandReceipt,
                        RoomCommandReceipt.id == RoomInstructionVersion.receipt_id,
                    )
                    .where(
                        RoomCommandReceipt.actor_user_id == actor.user_id,
                        RoomCommandReceipt.member_period_id == period,
                        RoomCommandReceipt.room_id == room_id,
                        RoomCommandReceipt.org_id == actor.org_id,
                        RoomCommandReceipt.tenant_id == actor.tenant_id,
                        RoomCommandReceipt.command_id == command.client_request_id,
                    )
                )
            )
            .tuples()
            .one_or_none()
        )
        pins = await _verified_files(db, *prior) if prior else ()
        if pins:
            await authorize_message_files(
                db, actor, room_id=room_id, file_version_ids=pins, authz=authz
            )
    return period


async def _verified_files(
    db: AsyncSession, version: RoomInstructionVersion, receipt: RoomCommandReceipt
) -> tuple[UUID, ...]:
    pins = await instruction_file_ids(
        db,
        tenant_id=version.tenant_id,
        org_id=version.org_id,
        room_id=version.room_id,
        instruction_version_id=version.id,
    )
    verify_room_instruction(version, receipt, file_version_ids=pins)
    return pins


async def _selected_files(
    db: AsyncSession, actor: OrgContext, room_id: UUID, command: RoomSettingCommand
) -> tuple[UUID, ...]:
    if not isinstance(command, RoomInstructionsCommand):
        return ()
    if "file_version_ids" in command.model_fields_set or command.expected_version == 0:
        return command.file_version_ids
    prior = (
        (
            await db.execute(
                select(RoomInstructionVersion, RoomCommandReceipt)
                .join(
                    RoomCommandReceipt, RoomCommandReceipt.id == RoomInstructionVersion.receipt_id
                )
                .where(
                    RoomInstructionVersion.room_id == room_id,
                    RoomInstructionVersion.org_id == actor.org_id,
                    RoomInstructionVersion.tenant_id == actor.tenant_id,
                    RoomInstructionVersion.version == command.expected_version,
                )
            )
        )
        .tuples()
        .one_or_none()
    )
    return await _verified_files(db, *prior) if prior else ()


def _scope(
    actor: OrgContext,
    room_id: UUID,
    command: RoomSettingCommand,
    period: UUID,
    target: UUID,
    digest: str,
    files: tuple[UUID, ...],
) -> RoomTextScope:
    return RoomTextScope(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=room_id,
        actor_user_id=actor.user_id,
        member_period_id=period,
        command_id=command.client_request_id,
        command_digest=digest,
        operation="instructions" if isinstance(command, RoomInstructionsCommand) else command.field,
        target_id=target,
        target_version=command.expected_version + 1,
        audience="room",
        instruction_file_version_ids=files,
    )


async def prepare_room_metadata(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomSettingCommand,
    *,
    command_digest: str,
) -> AdmittedRoomText:
    room, period = await _authorize(db, actor, authz, room_id)
    require_writable(room)
    policy = await read_room_text_policy(db, actor.tenant_id)
    target = uuid4() if isinstance(command, RoomInstructionsCommand) else room_id
    files = await _selected_files(db, actor, room_id, command)
    if files:
        await authorize_message_files(
            db, actor, room_id=room_id, file_version_ids=files, authz=authz
        )
    scope = _scope(actor, room_id, command, period, target, command_digest, files)
    # Release the read connection before a potentially remote detector is called.
    await db.rollback()
    return await inspect_room_text(scope, policy, command.text)


async def apply_room_metadata(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomSettingCommand,
    prepared: AdmittedRoomText,
    receipt: RoomCommandReceipt,
) -> dict[str, int]:
    room, period = await _authorize(db, actor, authz, room_id)
    require_writable(room)
    instructions = isinstance(command, RoomInstructionsCommand)
    target = prepared.scope.target_id if instructions else room.id
    if (
        receipt.tenant_id,
        receipt.org_id,
        receipt.actor_user_id,
        receipt.room_id,
        receipt.member_period_id,
        receipt.command_id,
        receipt.operation,
    ) != (
        actor.tenant_id,
        actor.org_id,
        actor.user_id,
        room.id,
        period,
        command.client_request_id,
        command.operation,
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)

    current = room.metadata_version
    if instructions:
        current = (
            await db.scalar(
                select(func.max(RoomInstructionVersion.version)).where(
                    RoomInstructionVersion.room_id == room.id,
                    RoomInstructionVersion.tenant_id == actor.tenant_id,
                    RoomInstructionVersion.org_id == actor.org_id,
                )
            )
            or 0
        )
    if command.expected_version != current:
        raise ConflictError("ROOM_SETTINGS_CHANGED", "다른 사람이 룸 설정을 변경했습니다.")
    files = await _selected_files(db, actor, room_id, command)
    scope = _scope(actor, room_id, command, period, target, receipt.request_digest, files)
    safe = await admitted_room_text(db, scope, prepared)
    version = scope.target_version
    if isinstance(command, RoomInstructionsCommand):
        db.add(
            RoomInstructionVersion(
                id=target,
                room_id=room.id,
                org_id=actor.org_id,
                tenant_id=actor.tenant_id,
                version=version,
                body=safe,
                created_by=actor.user_id,
                receipt_id=receipt.id,
                body_digest=admitted_room_text_digest(scope, prepared),
                policy_version=prepared.policy.version,
                policy_semantic_digest=room_policy_semantic_digest(prepared.policy),
                detector_version=prepared.policy.detector_version,
            )
        )
        kind, action = "room.instructions", audit_actions.ROOM_INSTRUCTIONS_UPDATE
    else:
        if command.field == "name":
            if len(safe) > 200:
                raise GateRejected(GateReason.LIMIT_EXCEEDED)
            room.name = safe
        else:
            room.purpose = safe
        room.metadata_version = version
        kind, action = "room.metadata", audit_actions.ROOM_UPDATE
    room.updated_at = room.last_activity_at = datetime.now(UTC)
    await db.flush()
    if files:
        await pin_instruction_files(
            db,
            actor,
            room_id=room_id,
            instruction_version_id=target,
            file_version_ids=files,
            authz=authz,
        )
    await append_event(
        db,
        actor,
        room_id=room.id,
        origin_kind="command",
        origin_id=receipt.id,
        ordinal=0,
        frame=0,
        kind=kind,
        audience="room",
        policy_version=prepared.policy.version,
        object_version=version,
    )
    await record_room_event(
        db, room, actor.user_id, action, {"field": scope.operation, "version": version}
    )
    return {"version": version}
