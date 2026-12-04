"""Append admitted revisions and resolve the immutable input of one assignment attempt."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.room_text import (
    AdmittedRoomText,
    admitted_room_text,
    admitted_room_text_digest,
)
from app.exceptions import ConflictError, ValidationError
from app.models.room_journal import RoomCommandReceipt, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage
from app.services.room_journal import lock_journal_writer

_OPERATIONS = {
    "posted": "room_post",
    "edited": "room_edit",
    "deleted": "room_delete",
    "hidden": "room_hide",
}


async def _verify_admission(
    db: AsyncSession,
    message: RoomMessage,
    receipt: RoomCommandReceipt,
    proof: AdmittedRoomText | None,
    *,
    state: str,
    version: int,
    agents: Sequence[UUID | str],
    people: Sequence[UUID | str],
    body: str | None,
    body_digest: str | None,
    policy_version: str | None,
    detector: str | None,
    semantics: str | None,
) -> None:
    if not isinstance(proof, AdmittedRoomText):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    scope = proof.scope
    if (
        (
            scope.tenant_id,
            scope.org_id,
            scope.room_id,
            scope.actor_user_id,
            scope.member_period_id,
            scope.command_id,
            scope.command_digest,
        )
        != (
            receipt.tenant_id,
            receipt.org_id,
            receipt.room_id,
            receipt.actor_user_id,
            receipt.member_period_id,
            receipt.command_id,
            receipt.request_digest,
        )
        or (scope.target_id, scope.target_version, scope.thread_id, scope.audience)
        != (message.id, version, message.thread_id, "room")
        or scope.operation != ("post" if state == "posted" else "edit")
        or (state == "posted" and scope.member_period_id != message.member_period_id)
        or scope.target_agent_ids != tuple(sorted({UUID(str(i)) for i in agents}))
        or scope.mentioned_user_ids != tuple(sorted({UUID(str(i)) for i in people}))
        or scope.reply_to_message_id != message.reply_to_message_id
        or scope.reply_to_result_id != message.reply_to_result_id
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    checked = await admitted_room_text(db, scope, proof)
    if (body, body_digest, policy_version, detector, semantics) != (
        checked,
        admitted_room_text_digest(scope, proof),
        proof.policy.version,
        proof.policy.detector_version,
        room_policy_semantic_digest(proof.policy),
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)


async def append_message_version(
    db: AsyncSession,
    actor: OrgContext,
    *,
    message: RoomMessage,
    expected_version: int,
    body: str | None,
    receipt: RoomCommandReceipt,
    policy_version: str | None,
    detector_version: str | None,
    state: str = "posted",
    admission: AdmittedRoomText | None = None,
    policy_semantic_digest: str | None = None,
    target_agent_ids: Sequence[UUID | str] = (),
    mentioned_user_ids: Sequence[UUID | str] = (),
    body_digest: str | None = None,
    moderation_reason: str | None = None,
) -> RoomMessageVersion:
    """The caller obtains content and policy pins from RoomGate before writing any text."""
    own = message.authored_in_period(actor.user_id, receipt.member_period_id)
    if (
        actor.tenant_id != message.tenant_id
        or actor.org_id != message.org_id
        or receipt.member_period_id is None
        or (receipt.tenant_id, receipt.org_id, receipt.room_id, receipt.actor_user_id)
        != (actor.tenant_id, actor.org_id, message.room_id, actor.user_id)
        or own != (state != "hidden")
    ):
        raise room_not_found()
    if (
        _OPERATIONS.get(state) != receipt.operation
        or expected_version < 0
        or (state == "posted") != (expected_version == 0)
        or (state in {"posted", "edited"}) != (body is not None and bool(body))
        or (state in {"deleted", "hidden"} and body is not None)
        or (
            moderation_reason is not None
            and (
                state != "hidden"
                or moderation_reason not in {"personal_data", "inappropriate", "other"}
            )
        )
    ):
        raise ValidationError("ROOM_MESSAGE_VERSION_INVALID", "메시지 변경 내용을 확인해 주세요.")
    await lock_journal_writer(db, actor, message.room_id)
    if state in {"posted", "edited"}:
        await _verify_admission(
            db,
            message,
            receipt,
            admission,
            state=state,
            version=expected_version + 1,
            agents=target_agent_ids,
            people=mentioned_user_ids,
            body=body,
            body_digest=body_digest,
            policy_version=policy_version,
            detector=detector_version,
            semantics=policy_semantic_digest,
        )
    values = {
        "message_id": message.id,
        "version": expected_version + 1,
        "body": body,
        "body_digest": body_digest,
        "state": state,
        "policy_version": policy_version,
        "detector_version": detector_version,
        "policy_semantic_digest": policy_semantic_digest,
        "moderation_reason": moderation_reason,
        "target_agent_ids": sorted({str(UUID(str(i))) for i in target_agent_ids}),
        "mentioned_user_ids": sorted({str(UUID(str(i))) for i in mentioned_user_ids}),
    }
    previous = await db.scalar(
        select(RoomMessageVersion).where(
            RoomMessageVersion.receipt_id == receipt.id,
            RoomMessageVersion.room_id == message.room_id,
            RoomMessageVersion.org_id == actor.org_id,
            RoomMessageVersion.tenant_id == actor.tenant_id,
        )
    )
    if previous is not None:
        if any(getattr(previous, k) != v for k, v in values.items()):
            raise ConflictError("ROOM_COMMAND_CONFLICT", "이미 처리한 요청과 내용이 다릅니다.")
        return previous
    await db.refresh(message, attribute_names=["current_version"])
    if (message.current_version or 0) != expected_version:
        raise ConflictError("ROOM_MESSAGE_CHANGED", "메시지가 변경되었습니다. 다시 확인해 주세요.")
    if expected_version:
        current = await db.scalar(
            select(RoomMessageVersion.state).where(
                RoomMessageVersion.message_id == message.id,
                RoomMessageVersion.room_id == message.room_id,
                RoomMessageVersion.version == expected_version,
            )
        )
        if current not in {"posted", "edited"}:
            raise ConflictError("ROOM_MESSAGE_CHANGED", "현재 메시지를 변경할 수 없습니다.")
    revision = RoomMessageVersion(
        room_id=message.room_id,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        receipt_id=receipt.id,
        **values,
    )
    db.add(revision)
    await db.flush()
    message.current_version = revision.version
    # The original i72 row remains the admission identity for work already in flight.
    await db.flush()
    return revision


async def assignment_input_version(
    db: AsyncSession, assignment: RoomAssignment
) -> RoomMessageVersion | None:
    if assignment.input_version is None:
        return None
    return await db.scalar(
        select(RoomMessageVersion).where(
            RoomMessageVersion.room_id == assignment.room_id,
            RoomMessageVersion.org_id == assignment.org_id,
            RoomMessageVersion.tenant_id == assignment.tenant_id,
            RoomMessageVersion.message_id == assignment.input_message_id,
            RoomMessageVersion.version == assignment.input_version,
        )
    )
