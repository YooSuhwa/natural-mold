"""Resolve the exact admitted revision, including preserved i72 fixture inputs."""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_peer_sender import RoomPeerSender
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.room_text import RoomTextScope, verify_room_text_digest
from app.models.room_journal import RoomCommandReceipt, RoomMessageVersion
from app.models.room_work import RoomMessage


@dataclass(frozen=True, slots=True)
class ExecutionText:
    body: str
    digest: str
    policy_version: str
    policy_semantic_digest: str | None
    detector_version: str | None
    agent_ids: tuple[UUID, ...]
    product: bool
    sender: RoomPeerSender | None = None
    earlier_body: str | None = None


async def read_execution_text(
    db: AsyncSession, message: RoomMessage, version: int | None
) -> ExecutionText:
    from app.conversation_gate.room_delivery import (
        ROOM_ASSIGNMENT_FIXTURE_TEXT,
        room_message_digest,
    )

    revision = None
    if version is not None:
        revision = await db.scalar(
            select(RoomMessageVersion)
            .where(
                RoomMessageVersion.tenant_id == message.tenant_id,
                RoomMessageVersion.org_id == message.org_id,
                RoomMessageVersion.room_id == message.room_id,
                RoomMessageVersion.message_id == message.id,
                RoomMessageVersion.version == version,
            )
            .execution_options(populate_existing=True)
        )
        if revision is None:
            raise GateRejected(GateReason.INVALID_ADMISSION)
    if not revision or revision.receipt_id is None:
        if (
            message.body != ROOM_ASSIGNMENT_FIXTURE_TEXT
            or not message.body_digest
            or not message.policy_version
            or message.body_digest != room_message_digest(message)
            or (revision is None and message.current_version is not None)
            or (
                revision is not None
                and (
                    revision.state != "posted"
                    or revision.version != 1
                    or revision.body != message.body
                    or revision.body_digest != message.body_digest
                )
            )
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)
        return ExecutionText(
            message.body,
            message.body_digest,
            message.policy_version,
            message.policy_semantic_digest,
            message.detector_version,
            _targets(message.target_agent_ids),
            False,
        )

    receipt = await db.scalar(
        select(RoomCommandReceipt).where(
            RoomCommandReceipt.id == revision.receipt_id,
            RoomCommandReceipt.room_id == message.room_id,
            RoomCommandReceipt.org_id == message.org_id,
            RoomCommandReceipt.tenant_id == message.tenant_id,
        )
    )
    if receipt is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return verify_room_message_version(message, revision, receipt)


def verify_room_message_version(
    message: RoomMessage, revision: RoomMessageVersion, receipt: RoomCommandReceipt
) -> ExecutionText:
    """Authenticate preselected rows before projecting text, recipients or a reply."""
    scope_ids = (message.tenant_id, message.org_id, message.room_id)
    operation = "post" if revision.version == 1 else "edit"
    if (
        message.author_kind != "human"
        or message.author_room_agent_id is not None
        or (revision.tenant_id, revision.org_id, revision.room_id) != scope_ids
        or (receipt.tenant_id, receipt.org_id, receipt.room_id) != scope_ids
        or message.id != revision.message_id
        or revision.receipt_id != receipt.id
        or revision.state != ("posted" if operation == "post" else "edited")
        or revision.body is None
        or not revision.body_digest
        or not revision.policy_version
        or not revision.policy_semantic_digest
        or not revision.detector_version
        or receipt.member_period_id is None
        or receipt.actor_user_id != message.author_user_id
        or receipt.operation != f"room_{operation}"
        or (
            operation == "post"
            and (
                str(receipt.command_id) != message.client_request_id
                or receipt.member_period_id != message.member_period_id
            )
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    targets = _targets(revision.target_agent_ids)
    scope = RoomTextScope(
        tenant_id=message.tenant_id,
        org_id=message.org_id,
        room_id=message.room_id,
        actor_user_id=message.author_user_id,
        member_period_id=receipt.member_period_id,
        command_id=receipt.command_id,
        command_digest=receipt.request_digest,
        operation=operation,
        target_id=message.id,
        target_version=revision.version,
        audience="room",
        thread_id=message.thread_id,
        target_agent_ids=targets,
        mentioned_user_ids=_targets(revision.mentioned_user_ids),
        reply_to_message_id=message.reply_to_message_id,
        reply_to_result_id=message.reply_to_result_id,
    )
    verify_room_text_digest(
        scope,
        text=revision.body,
        policy_version=revision.policy_version,
        semantic_digest=revision.policy_semantic_digest,
        detector=revision.detector_version,
        digest=revision.body_digest,
    )
    return ExecutionText(
        revision.body,
        revision.body_digest,
        revision.policy_version,
        revision.policy_semantic_digest,
        revision.detector_version,
        targets,
        True,
    )


def _targets(values: list[str]) -> tuple[UUID, ...]:
    try:
        ids = tuple(UUID(item) for item in values)
    except (ValueError, TypeError, AttributeError):
        raise GateRejected(GateReason.INVALID_ADMISSION) from None
    if ids != tuple(sorted(set(ids))) or list(values) != [str(item) for item in ids]:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return ids
