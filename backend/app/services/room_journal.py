"""Room-scoped command replay and body-free journal, in the caller's transaction."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from hmac import compare_digest
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command, room_command_held
from app.authz.room_access import room_not_found
from app.exceptions import ConflictError, ValidationError
from app.jobs import wake
from app.models.room import Room
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomRequest
from app.services.ag_ui_request_digest import ReceiptDigests, ag_ui_request_digest, receipt_digests

OPERATIONS = frozenset(
    {
        "room_post",
        "room_edit",
        "room_delete",
        "room_hide",
        "room_assign",
        "room_cancel",
        "room_close_request",
        "room_followup",
        "room_answer",
        "room_confirm",
        "room_publish",
        "room_retry",
        "room_decide_assignment",
        "room_metadata",
        "room_instructions",
        "room_reassign",
        "room_register_file",
        "room_rename_file",
        "room_publish_file",
        "room_revoke_file",
        "room_update_metadata",
        "room_update_instruction",
        "room_confirm_success",
        "room_confirm_failure",
        "room_approve",
        "room_reject",
        "room_accept",
        "room_resume",
    }
)
EVENT_KINDS = frozenset(
    {
        "message.posted",
        "message.edited",
        "message.deleted",
        "message.hidden",
        "assignment.status",
        "approval.status",
        "wait.status",
        "result.published",
        "progress.updated",
        "instruction.updated",
        "supplement.accepted",
        "supplement.review_required",
        "file.published",
        "file.revoked",
        "room.metadata",
        "room.instructions",
        "room.updated",
        "metadata.updated",
    }
)
ORIGINS = frozenset(
    {
        "command",
        "supplement",
        "run",
        "assignment",
        "approval",
        "instruction",
        "file",
        "publication",
        "progress",
        "room_file_version",
        "wait",
        "room",
    }
)
STATUSES = frozenset(
    {
        "queued",
        "needs_review",
        "running",
        "waiting",
        "completed",
        "failed",
        "canceled",
        "rejected",
        "pending",
        "resumed",
        "edited",
        "answered",
        "approved",
        "expired",
        "resolved",
        "closed",
        "open",
        "withdrawn",
    }
)
WAIT_REASONS = frozenset(
    {
        "turn",
        "budget",
        "held",
        "stop",
        "result_unknown",
        "approval",
        "question",
        "connection",
    }
)
RESULT_IDS = frozenset(
    {
        "messageId",
        "threadId",
        "requestId",
        "assignmentId",
        "taskId",
        "waitId",
        "proposalId",
        "resultId",
        "fileId",
        "fileVersionId",
        "attributionFileVersionId",
        "candidateId",
        "publicationId",
        "instructionVersionId",
    }
)
WORK_STATUSES = frozenset(
    {
        "result_unknown",
        "waiting",
        "applied",
        "proposed",
        "accepted",
        "rejected",
        "stopping",
        "superseded",
        "held",
        "ready",
        "expired",
    }
)


def room_wake_key(room_id: UUID) -> str:
    return f"room:{room_id}"


def _scope(actor: OrgContext, room_id: UUID) -> tuple[ColumnElement[bool], ...]:
    return Room.id == room_id, Room.tenant_id == actor.tenant_id, Room.org_id == actor.org_id


def _invalid() -> ValidationError:
    return ValidationError("ROOM_JOURNAL_INVALID", "기록할 방 변경 사항을 확인해 주세요.")


def _conflict() -> ConflictError:
    return ConflictError("ROOM_COMMAND_CONFLICT", "이미 처리한 요청과 내용이 다릅니다.")


async def lock_journal_writer(db: AsyncSession, actor: OrgContext, room_id: UUID) -> None:
    if not room_command_held(db, room_id, tenant_id=actor.tenant_id, org_id=actor.org_id):
        await lock_room_command(db, actor, room_id)


def command_digests(
    actor: OrgContext,
    *,
    room_id: UUID,
    command_id: UUID,
    operation: str,
    payload: object,
    member_period_id: UUID | None = None,
) -> ReceiptDigests:
    if operation not in OPERATIONS:
        raise _invalid()
    canonical = ag_ui_request_digest(
        [
            "room-command-v1",
            str(actor.org_id),
            str(room_id),
            str(actor.user_id),
            str(member_period_id) if member_period_id else None,
            str(command_id),
            operation,
            payload,
        ]
    )
    return receipt_digests(actor.tenant_id, canonical, prohibit_original=True)


async def _lookup(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    command_id: UUID,
    digests: ReceiptDigests,
) -> RoomCommandReceipt | None:
    receipt = await db.scalar(
        select(RoomCommandReceipt)
        .where(
            RoomCommandReceipt.org_id == actor.org_id,
            RoomCommandReceipt.tenant_id == actor.tenant_id,
            RoomCommandReceipt.room_id == room_id,
            RoomCommandReceipt.actor_user_id == actor.user_id,
            RoomCommandReceipt.command_id == command_id,
        )
        .execution_options(populate_existing=True)
    )
    if receipt is not None and (
        not receipt.digest_version.startswith("tenant-hmac-v1:")
        or not compare_digest(receipt.request_digest, digests.select(receipt.digest_version)[1])
    ):
        raise _conflict()
    return receipt


async def lookup_command(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    command_id: UUID,
    operation: str,
    payload: object,
    member_period_id: UUID | None = None,
) -> RoomCommandReceipt | None:
    """Read a receipt only after the endpoint has checked the actor's current authority."""
    return await _lookup(
        db,
        actor,
        room_id,
        command_id,
        command_digests(
            actor,
            room_id=room_id,
            command_id=command_id,
            operation=operation,
            payload=payload,
            member_period_id=member_period_id,
        ),
    )


async def claim_command(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    command_id: UUID,
    operation: str,
    payload: object,
    member_period_id: UUID | None = None,
) -> tuple[RoomCommandReceipt, bool]:
    digests = command_digests(
        actor,
        room_id=room_id,
        command_id=command_id,
        operation=operation,
        payload=payload,
        member_period_id=member_period_id,
    )
    await lock_journal_writer(db, actor, room_id)
    if old := await _lookup(db, actor, room_id, command_id, digests):
        return old, True
    version, digest = digests.select(None)
    receipt = RoomCommandReceipt(
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=room_id,
        actor_user_id=actor.user_id,
        member_period_id=member_period_id,
        command_id=command_id,
        operation=operation,
        digest_version=version,
        request_digest=digest,
    )
    db.add(receipt)
    await db.flush()
    return receipt, False


def _uuid_string(value: object) -> bool:
    try:
        return isinstance(value, str) and str(UUID(value)) == value
    except ValueError:
        return False


async def finish_command(
    db: AsyncSession, receipt: RoomCommandReceipt, result: dict[str, object]
) -> RoomCommandReceipt:
    """Persist only stable delivery references. Replaying does not read later mutable state."""
    for key, val in result.items():
        if key in RESULT_IDS and _uuid_string(val):
            continue
        if key == "assignmentIds" and isinstance(val, list) and all(_uuid_string(v) for v in val):
            continue
        if key in {"messageVersion", "version"} and type(val) is int and val >= 1:
            continue
        if (
            key == "automationKind"
            and receipt.operation == "room_post"
            and val in ("schedule", "webhook")
        ):
            continue
        if key == "workStatus" and isinstance(val, str) and val in WORK_STATUSES:
            continue
        raise _invalid()
    if receipt.result is None:
        receipt.result = dict(result)
        await db.flush()
    elif receipt.result != result:
        raise _conflict()
    return receipt


async def journal_watermark(db: AsyncSession, actor: OrgContext, *, room_id: UUID) -> int:
    horizon = await db.scalar(select(Room.journal_seq).where(*_scope(actor, room_id)))
    if horizon is None:
        raise room_not_found()
    return horizon


@asynccontextmanager
async def snapshot_journal(
    db: AsyncSession, actor: OrgContext, *, room_id: UUID
) -> AsyncIterator[int]:
    """Hold a shared room lock through the snapshot's final materialization in this transaction."""
    horizon = await db.scalar(
        select(Room.journal_seq).where(*_scope(actor, room_id)).with_for_update(read=True)
    )
    if horizon is None:
        raise room_not_found()
    yield horizon


async def journal_page(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    after: int,
    through: int,
    limit: int = 100,
) -> list[RoomEvent]:
    """Internal candidate refs. A recipient projection must authorize any returned wire data."""
    if after < 0 or through < 0 or not 1 <= limit <= 1000:
        raise _invalid()
    return list(
        await db.scalars(
            select(RoomEvent)
            .where(
                RoomEvent.org_id == actor.org_id,
                RoomEvent.tenant_id == actor.tenant_id,
                RoomEvent.room_id == room_id,
                RoomEvent.seq > after,
                RoomEvent.seq <= through,
            )
            .order_by(RoomEvent.seq)
            .limit(limit)
        )
    )


async def append_event(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    origin_kind: str,
    origin_id: UUID,
    ordinal: int,
    frame: int,
    kind: str,
    policy_version: str,
    audience: str = "room",
    recipient_user_id: UUID | None = None,
    message_id: UUID | None = None,
    message_version: int | None = None,
    request_id: UUID | None = None,
    assignment_id: UUID | None = None,
    status: str | None = None,
    wait_reason: str | None = None,
    attempt_no: int | None = None,
    is_current: bool | None = None,
    object_version: int | None = None,
) -> RoomEvent:
    if (
        kind not in EVENT_KINDS
        or origin_kind not in ORIGINS
        or min(ordinal, frame) < 0
        or not policy_version
        or len(policy_version) > 64
        or audience not in {"room", "requester"}
        or (audience == "room") != (recipient_user_id is None)
        or (message_id is None) != (message_version is None)
        or (assignment_id and not request_id)
        or (status is not None and status not in STATUSES)
        or (
            wait_reason is not None and (audience != "requester" or wait_reason not in WAIT_REASONS)
        )
    ):
        raise _invalid()
    if (origin_kind == "progress") != (kind == "progress.updated"):
        raise _invalid()
    if kind == "progress.updated":
        from app.models.room_progress import RoomProgressSource

        s = RoomProgressSource
        if (
            audience != "requester"
            or actor.user_id != recipient_user_id
            or object_version is None
            or request_id is None
            or assignment_id is None
            or any(
                value is not None
                for value in (message_id, status, wait_reason, attempt_no, is_current)
            )
            or not await db.scalar(
                select(s.id)
                .join(RoomRequest, RoomRequest.id == s.request_id)
                .where(
                    s.room_id == room_id,
                    s.tenant_id == actor.tenant_id,
                    s.org_id == actor.org_id,
                    s.progress_id == origin_id,
                    s.ordinal == ordinal,
                    s.frame == frame,
                    s.object_version == object_version,
                    s.policy_version == policy_version,
                    s.request_id == request_id,
                    s.assignment_id == assignment_id,
                    RoomRequest.room_id == s.room_id,
                    RoomRequest.member_period_id == s.member_period_id,
                    RoomRequest.requester_user_id == actor.user_id,
                )
            )
        ):
            raise _invalid()
    await lock_journal_writer(db, actor, room_id)
    scope = (
        RoomEvent.room_id == room_id,
        RoomEvent.org_id == actor.org_id,
        RoomEvent.tenant_id == actor.tenant_id,
    )
    prior = await db.scalar(
        select(RoomEvent).where(
            *scope,
            RoomEvent.origin_kind == origin_kind,
            RoomEvent.origin_id == origin_id,
            RoomEvent.ordinal == ordinal,
            RoomEvent.frame == frame,
        )
    )
    fields = {
        "kind": kind,
        "audience": audience,
        "recipient_user_id": recipient_user_id,
        "message_id": message_id,
        "message_version": message_version,
        "request_id": request_id,
        "assignment_id": assignment_id,
        "policy_version": policy_version,
        "status": status,
        "wait_reason": wait_reason,
        "attempt_no": attempt_no,
        "is_current": is_current,
    }
    if prior is not None:
        if any(getattr(prior, k) != v for k, v in fields.items()) or (
            object_version is not None and object_version != prior.object_version
        ):
            raise _conflict()
        return prior
    if origin_kind == "command" and not await db.scalar(
        select(RoomCommandReceipt.id).where(
            RoomCommandReceipt.id == origin_id,
            RoomCommandReceipt.room_id == room_id,
            RoomCommandReceipt.org_id == actor.org_id,
            RoomCommandReceipt.tenant_id == actor.tenant_id,
        )
    ):
        raise _invalid()
    if (origin_kind == "supplement") != (kind == "supplement.review_required"):
        raise _invalid()
    if kind in {"supplement.accepted", "supplement.review_required"}:
        review = kind == "supplement.review_required"
        if (
            audience != "requester"
            or (not review and recipient_user_id != actor.user_id)
            or ordinal != (1 if review else 0)
            or frame != 0
            or request_id is None
            or assignment_id is None
            or any(v is not None for v in (message_id, wait_reason, attempt_no, is_current))
            or (review and (status != "needs_review" or object_version != 1))
            or (not review and (origin_kind != "command" or status is not None))
        ):
            raise _invalid()
        supplement = select(RoomSupplement.id).where(
            RoomSupplement.room_id == room_id,
            RoomSupplement.tenant_id == actor.tenant_id,
            RoomSupplement.org_id == actor.org_id,
            RoomSupplement.requester_user_id == recipient_user_id,
            RoomSupplement.request_id == request_id,
            RoomSupplement.assignment_id == assignment_id,
            RoomSupplement.policy_version == policy_version,
        )
        if review:
            supplement = supplement.where(
                RoomSupplement.id == origin_id,
                RoomSupplement.review_required_at.is_not(None),
                RoomSupplement.dispatched_at.is_(None),
            )
        else:
            supplement = supplement.where(RoomSupplement.receipt_id == origin_id)
        if await db.scalar(supplement) is None:
            raise _invalid()
    if kind.startswith("message."):
        revision = await db.scalar(
            select(RoomMessageVersion).where(
                RoomMessageVersion.room_id == room_id,
                RoomMessageVersion.message_id == message_id,
                RoomMessageVersion.version == message_version,
                RoomMessageVersion.tenant_id == actor.tenant_id,
                RoomMessageVersion.org_id == actor.org_id,
            )
        )
        if (
            revision is None
            or origin_kind != "command"
            or revision.receipt_id != origin_id
            or kind != f"message.{revision.state}"
        ):
            raise _invalid()
    if (
        request_id
        and recipient_user_id
        and not await db.scalar(
            select(RoomRequest.id).where(
                RoomRequest.room_id == room_id,
                RoomRequest.id == request_id,
                RoomRequest.requester_user_id == recipient_user_id,
            )
        )
    ):
        raise _invalid()
    if object_version is None:
        if message_version is not None and kind.startswith("message."):
            object_version = message_version
        else:
            identity = (
                RoomEvent.assignment_id == assignment_id
                if assignment_id is not None
                else RoomEvent.origin_id == origin_id
            )
            maximum = await db.scalar(
                select(func.max(RoomEvent.object_version)).where(
                    *scope,
                    RoomEvent.kind == kind,
                    RoomEvent.audience == audience,
                    RoomEvent.recipient_user_id == recipient_user_id,
                    identity,
                )
            )
            # One requester also sees the public status frame. Graded versions keep
            # their private state newer without exposing its change count to peers.
            if kind == "assignment.status":
                object_version = (
                    maximum + 2 if maximum is not None else 1 if audience == "room" else 2
                )
            else:
                object_version = (maximum or 0) + 1
    if object_version < 1:
        raise _invalid()
    visibility_change = audience == "room" and kind in {
        "message.edited",
        "message.hidden",
        "message.deleted",
        "file.revoked",
    }
    # Counter changes alone must not update the room's visible activity or timestamps.
    seq = (
        await db.execute(
            update(Room)
            .where(*_scope(actor, room_id))
            .values(
                journal_seq=Room.journal_seq + 1,
                journal_visibility_version=Room.journal_visibility_version + int(visibility_change),
                updated_at=Room.updated_at,
            )
            .returning(Room.journal_seq)
        )
    ).scalar_one()
    event = RoomEvent(
        room_id=room_id,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        seq=seq,
        origin_kind=origin_kind,
        origin_id=origin_id,
        ordinal=ordinal,
        frame=frame,
        object_version=object_version,
        **fields,
    )
    db.add(event)
    await db.flush()
    await wake.announce(db, room_wake_key(room_id))
    return event
