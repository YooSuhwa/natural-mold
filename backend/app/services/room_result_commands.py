"""A requester's explicit release of one immutable, inspected result version."""

import hmac
import secrets
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_text import read_room_text_policy, recheck_room_policy
from app.conversation_gate.stream_text import checked_message_text
from app.exceptions import ConflictError
from app.models.room_journal import RoomCommandReceipt
from app.schemas.room_publish_command import RoomPublish
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_journal import append_event
from app.services.room_result_projection import result_publishable
from app.services.room_result_release_access import CheckedPublishAccess, authorize_room_publish

_SIGNING_KEY = secrets.token_bytes(32)


def _conflict() -> ConflictError:
    return ConflictError(
        "ROOM_RESULT_VERSION_CONFLICT", "현재 배정과 공개할 결과 버전을 확인해 주세요."
    )


@dataclass(frozen=True, slots=True)
class PreparedPublication:
    policy: GatePolicy
    body: str = field(repr=False)
    signature: bytes = field(repr=False)


def _seal(
    actor: OrgContext, room_id: UUID, command: RoomPublish, policy: GatePolicy, body: str
) -> bytes:
    digest = ag_ui_request_digest(
        [
            "room-result-publication/v1",
            str(actor.tenant_id),
            str(actor.org_id),
            str(actor.user_id),
            str(room_id),
            command.model_dump(mode="json", by_alias=True),
            policy.version,
            body,
        ]
    )
    return hmac.digest(_SIGNING_KEY, digest.encode(), "sha256")


async def prepare_room_publish(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomPublish,
    checked: CheckedPublishAccess | None,
) -> PreparedPublication:
    result, attempt, _, _ = await authorize_room_publish(
        db, actor, authz, room_id, command, checked
    )
    if result.version != command.expected_version or not await result_publishable(
        db, result, attempt
    ):
        raise _conflict()
    await db.refresh(result, attribute_names=["body"])
    body = result.body
    policy = await read_room_text_policy(db, actor.tenant_id)
    await db.rollback()
    safe = await checked_message_text(policy, body, direction="egress")
    if not safe.strip():
        raise GateRejected(GateReason.POLICY_BLOCKED)
    return PreparedPublication(policy, safe, _seal(actor, room_id, command, policy, safe))


async def apply_room_publish(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomPublish,
    prepared: PreparedPublication,
    checked: CheckedPublishAccess | None,
    receipt: RoomCommandReceipt,
) -> dict[str, object]:
    if (
        not isinstance(prepared, PreparedPublication)
        or not hmac.compare_digest(
            prepared.signature, _seal(actor, room_id, command, prepared.policy, prepared.body)
        )
        or (
            receipt.tenant_id,
            receipt.org_id,
            receipt.room_id,
            receipt.actor_user_id,
            receipt.command_id,
            receipt.operation,
        )
        != (
            actor.tenant_id,
            actor.org_id,
            room_id,
            actor.user_id,
            command.client_request_id,
            command.operation,
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    result, assignment, request, thread_id = await authorize_room_publish(
        db, actor, authz, room_id, command, checked
    )
    if (
        receipt.member_period_id != request.member_period_id
        or result.version != command.expected_version
        or not await result_publishable(db, result, assignment)
    ):
        raise _conflict()
    await recheck_room_policy(db, actor.tenant_id, prepared.policy)
    result.approved_receipt_id = receipt.id
    result.approved_policy_version = prepared.policy.version
    result.approved_body = prepared.body
    await db.flush()
    await append_event(
        db,
        actor,
        room_id=room_id,
        origin_kind="publication",
        origin_id=receipt.id,
        ordinal=0,
        frame=0,
        kind="result.published",
        audience="room",
        request_id=request.id,
        assignment_id=assignment.id,
        policy_version=prepared.policy.version,
        object_version=result.version,
        attempt_no=assignment.attempt_no,
        is_current=assignment.is_current,
    )
    return {
        "resultId": str(result.id),
        "requestId": str(request.id),
        "assignmentId": str(assignment.id),
        "threadId": str(thread_id),
    }
