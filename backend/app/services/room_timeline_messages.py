"""Project only the current admitted version of a human Room post."""

from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from hmac import compare_digest
from typing import Literal
from uuid import UUID, uuid5

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_message_source import verify_room_message_version
from app.conversation_gate.room_text import room_text_commands_available
from app.conversation_gate.stream_text import checked_message_text
from app.models.room import Room
from app.models.room_file import RoomMessageFile, RoomMessageFileOutput
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.schemas.room_authors import ParticipantKind, RoomTimelineAuthor
from app.schemas.room_timeline import RoomTimelineMessage
from app.services.room_journal import command_digests
from app.services.room_message_public_origin import has_public_message_origin
from app.services.room_result_projection import resolve_public_result_reply
from app.services.room_timeline_scope import RoomTimelineScope

_PROJECTION_IDENTITY = "room_public_message_source"

type MessageState = Literal["posted", "edited", "deleted", "hidden"]
_OPERATIONS: dict[str, str] = {
    "posted": "room_post",
    "edited": "room_edit",
    "deleted": "room_delete",
    "hidden": "room_hide",
}


@dataclass(frozen=True, slots=True)
class StoredRoomMessage:
    message: RoomMessage
    version: int
    state: MessageState
    body: str | None = field(repr=False)
    user_ids: tuple[UUID, ...] = ()
    agent_ids: tuple[UUID, ...] = ()
    automation_kind: Literal["schedule", "webhook"] | None = None


def _verified_tombstone(
    message: RoomMessage, revision: RoomMessageVersion, receipt: RoomCommandReceipt
) -> bool:
    if (
        revision.body is not None
        or revision.version <= 1
        or (revision.state == "deleted" and receipt.actor_user_id != message.author_user_id)
        or (
            revision.state == "hidden"
            and revision.moderation_reason not in ("personal_data", "inappropriate", "other")
        )
    ):
        return False
    # Unlike posted text, the complete submitted tombstone has no private field to restore.
    payload = {
        "clientRequestId": str(receipt.command_id),
        "operation": receipt.operation,
        "messageId": str(message.id),
        "expectedVersion": revision.version - 1,
    }
    if revision.state == "hidden":
        payload["reason"] = revision.moderation_reason
    digest = command_digests(
        OrgContext(
            org_id=message.org_id, tenant_id=message.tenant_id, user_id=receipt.actor_user_id
        ),
        room_id=message.room_id,
        member_period_id=receipt.member_period_id,
        operation=receipt.operation,
        command_id=receipt.command_id,
        payload=payload,
    )
    return compare_digest(digest.select(receipt.digest_version)[1], receipt.request_digest)


@dataclass(frozen=True, slots=True)
class _MessageReadScope:
    tenant_id: UUID
    org_id: UUID
    room_id: UUID
    policy: GatePolicy
    assignment_id: UUID | None


def _published_versions(
    tenant_id: UUID,
    org_id: UUID,
    room_id: UUID,
) -> Select[tuple[RoomMessage, RoomMessageVersion, RoomCommandReceipt, RoomEvent]]:
    message, revision, receipt, journal = (
        RoomMessage,
        RoomMessageVersion,
        RoomCommandReceipt,
        RoomEvent,
    )
    return (
        select(message, revision, receipt, journal)
        .join(
            revision,
            (revision.message_id == message.id) & (revision.version == message.current_version),
        )
        .join(receipt, receipt.id == revision.receipt_id)
        .join(
            journal,
            (journal.origin_id == receipt.id)
            & (journal.message_id == message.id)
            & (journal.message_version == revision.version),
        )
        .where(
            *(model.room_id == room_id for model in (message, revision, receipt, journal)),
            *(model.org_id == org_id for model in (message, revision, receipt, journal)),
            *(model.tenant_id == tenant_id for model in (message, revision, receipt, journal)),
            message.author_kind == "human",
            journal.origin_kind == "command",
            journal.audience == "room",
            journal.recipient_user_id.is_(None),
            journal.assignment_id.is_(None),
            journal.ordinal == 0,
            journal.frame == 0,
            journal.object_version == revision.version,
            receipt.result.is_not(None),
        )
        # The i72 row retains the first text even after withdrawal. Only the current
        # publication revision may supply a body; do not expire other ORM callers' entities.
        .options(defer(message.body, raiseload=True))
        .execution_options(populate_existing=True, identity_token=_PROJECTION_IDENTITY)
    )


async def load_current_room_message_source(
    db: AsyncSession,
    *,
    tenant_id: UUID,
    org_id: UUID,
    room_id: UUID,
    message_id: UUID,
    assignment_id: UUID | None = None,
    event: RoomEvent | None = None,
) -> StoredRoomMessage | None:
    """Resolve an admitted stored rendition. Current recipient output checks still apply."""
    message, revision, journal = RoomMessage, RoomMessageVersion, RoomEvent
    query = _published_versions(tenant_id, org_id, room_id).where(message.id == message_id)
    if event is not None:
        query = query.where(
            journal.id == event.id,
            journal.origin_id == event.origin_id,
            revision.version == event.message_version,
            journal.kind == event.kind,
        )
    if assignment_id is not None:
        belongs = (
            select(RoomAssignment.id)
            .join(RoomRequest, RoomRequest.id == RoomAssignment.request_id)
            .where(
                RoomAssignment.id == assignment_id,
                RoomRequest.id == journal.request_id,
                RoomRequest.message_id == message.id,
                *(model.room_id == room_id for model in (RoomRequest, RoomAssignment)),
                *(model.org_id == org_id for model in (RoomRequest, RoomAssignment)),
                *(model.tenant_id == tenant_id for model in (RoomRequest, RoomAssignment)),
            )
        )
        query = query.where(belongs.exists())
    row = (await db.execute(query)).tuples().one_or_none()
    if row is None:
        return None
    source, current, command, publication = row
    if not _matching_receipt(source, current, command, publication):
        return None
    if current.state in ("deleted", "hidden"):
        if not _verified_tombstone(source, current, command) or not await has_public_message_origin(
            db, source
        ):
            return None
        return StoredRoomMessage(source, current.version, current.state, None)

    return _admitted_text(source, current, command, publication)


def _matching_receipt(
    source: RoomMessage,
    current: RoomMessageVersion,
    command: RoomCommandReceipt,
    publication: RoomEvent,
) -> bool:
    result = command.result
    return not (
        not isinstance(result, dict)
        or result.get("messageId") != str(source.id)
        or result.get("threadId") != str(source.thread_id)
        or type(result.get("messageVersion")) is not int
        or result.get("messageVersion") != current.version
        or not command.digest_version.startswith("tenant-hmac-v1:")
        or command.member_period_id is None
        or current.state not in _OPERATIONS
        or command.operation != _OPERATIONS[current.state]
        or publication.kind != f"message.{current.state}"
    )


def _admitted_text(
    source: RoomMessage,
    current: RoomMessageVersion,
    command: RoomCommandReceipt,
    publication: RoomEvent,
) -> StoredRoomMessage | None:
    if (
        current.state not in ("posted", "edited")
        or publication.policy_version != current.policy_version
    ):
        return None
    try:
        admitted = verify_room_message_version(source, current, command)
        users = tuple(UUID(value) for value in current.mentioned_user_ids)
    except GateRejected as exc:
        if exc.status == 503:
            raise
        return None
    except (TypeError, ValueError, AttributeError):
        return None
    kind = (command.result or {}).get("automationKind")
    return StoredRoomMessage(
        source,
        current.version,
        current.state,
        admitted.body,
        users,
        admitted.agent_ids,
        "schedule" if kind == "schedule" else "webhook" if kind == "webhook" else None,
    )


async def _current(
    db: AsyncSession,
    scope: RoomTimelineScope | _MessageReadScope,
    message_id: UUID,
    *,
    event: RoomEvent | None = None,
) -> StoredRoomMessage | None:
    stored = await load_current_room_message_source(
        db,
        tenant_id=scope.tenant_id,
        org_id=scope.org_id,
        room_id=scope.room_id,
        assignment_id=scope.assignment_id,
        message_id=message_id,
        event=event,
    )
    if stored is None or stored.body is None:
        return stored
    safe = await _display_text(scope.policy, stored.body)
    return replace(stored, body=safe) if safe is not None else None


async def _display_text(policy: GatePolicy, body: str) -> str | None:
    try:
        safe = await checked_message_text(policy, body, direction="egress")
    except GateRejected as exc:
        if exc.status == 503:
            raise
        return None
    return safe if safe.strip() else None


async def _anchors(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    source: RoomMessage,
) -> tuple[UUID, UUID | None]:
    # A formerly visible parent may be withdrawn or blocked by today's company policy.
    anchors = {
        value
        for value in (source.thread_id, source.reply_to_message_id)
        if value is not None and value != source.id
    }
    visible: dict[UUID, StoredRoomMessage] = {}
    for anchor in anchors:
        row = await _current(db, scope, anchor)
        if row is not None and row.message.thread_id == source.thread_id:
            visible[anchor] = row
    thread_id = source.thread_id if source.thread_id in visible else source.id
    reply = source.reply_to_message_id
    if reply is not None and reply in visible:
        return thread_id, reply
    if source.reply_to_result_id is not None:
        result = await resolve_public_result_reply(
            db,
            actor,
            scope.room_id,
            source.reply_to_result_id,
            authz=scope.authz,
        )
        if (
            result is not None
            and result.id == source.reply_to_result_id
            and result.thread_id == source.thread_id
        ):
            return thread_id, result.id
    return thread_id, None


async def message_author(
    scope: RoomTimelineScope,
    author_user_id: UUID,
    member_period_id: UUID | None,
    posted_name: str | None,
) -> RoomTimelineAuthor:
    directory = scope.directory
    if member_period_id is None or directory.member_periods.get(author_user_id) != member_period_id:
        return RoomTimelineAuthor(kind="anonymous")
    if (
        posted_name
        and posted_name not in directory.inspected_names
        and directory.get("user", author_user_id) is not None
    ):
        directory = await directory.with_posted_names(scope.policy, (posted_name,))
    return directory.author("user", author_user_id, posted_name=posted_name)


def message_capabilities(
    scope: RoomTimelineScope, author_user_id: UUID, member_period_id: UUID | None
) -> tuple[bool, bool, bool]:
    own = author_user_id == scope.user_id and member_period_id == scope.period_id
    can_delete = own and scope.writable
    can_hide = not own and not scope.archived and "can_moderate" in scope.permissions
    return can_delete and room_text_commands_available(), can_delete, can_hide


async def project_message(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    event: RoomEvent,
) -> RoomTimelineMessage | None:
    scope.require_actor(actor)
    if (
        (event.tenant_id, event.org_id, event.room_id)
        != (actor.tenant_id, actor.org_id, scope.room_id)
        or event.kind
        not in {"message.posted", "message.edited", "message.deleted", "message.hidden"}
        or event.origin_kind != "command"
        or event.audience != "room"
        or event.recipient_user_id is not None
        or event.message_id is None
        or event.message_version is None
    ):
        return None
    visible = await _current(db, scope, event.message_id, event=event)
    if visible is None:
        return None
    message = visible.message
    thread_id, reply_id = await _anchors(db, actor, scope, message)
    if visible.state in ("deleted", "hidden"):
        # Keep the original thread position without restoring author, recipients or body.
        return RoomTimelineMessage(
            id=message.id,
            thread_id=thread_id,
            version=visible.version,
            state=visible.state,
            created_at=message.created_at,
            author=RoomTimelineAuthor(kind="anonymous"),
        )
    directory = scope.directory
    author = await message_author(
        scope, message.author_user_id, message.member_period_id, message.author_name_snapshot
    )
    mentions: list[RoomTimelineAuthor] = []
    recipients: tuple[tuple[ParticipantKind, tuple[UUID, ...]], ...] = (
        ("user", visible.user_ids),
        ("agent", visible.agent_ids),
    )
    for kind, ids in recipients:
        for member_id in ids:
            if directory.get(kind, member_id) is not None:
                mentions.append(directory.author(kind, member_id))
    can_edit, can_delete, can_hide = message_capabilities(
        scope, message.author_user_id, message.member_period_id
    )
    return RoomTimelineMessage(
        id=message.id,
        thread_id=thread_id,
        reply_to_id=reply_id,
        version=visible.version,
        state=visible.state,
        created_at=message.created_at,
        body=visible.body,
        author=author,
        mentions=mentions,
        automation_kind=visible.automation_kind,
        work_request=True if event.request_id == uuid5(message.id, "request") else None,
        can_edit=can_edit and visible.automation_kind is None,
        can_delete=can_delete,
        can_hide=can_hide,
    )


async def visible_thread_root(db: AsyncSession, scope: RoomTimelineScope, thread_id: UUID) -> bool:
    source = await _current(db, scope, thread_id)
    # A verified, anonymous withdrawal still occupies its original public position.
    return source is not None and source.message.thread_id == source.message.id == thread_id


async def mentioned_message_thread(
    db: AsyncSession, scope: RoomTimelineScope, message_id: UUID
) -> UUID | None:
    source = await _current(db, scope, message_id)
    if source is None or not source.body or scope.user_id not in source.user_ids:
        return None
    return source.message.thread_id


async def routing_request_text(
    db: AsyncSession, scope: RoomTimelineScope, message_id: UUID, version: int | None
) -> str | None:
    source = await _current(db, scope, message_id)
    if source and source.state == "posted" and source.message.current_version == version:
        return source.body
    return None


async def room_work_message_label(
    db: AsyncSession, scope: RoomTimelineScope, message_id: UUID
) -> tuple[UUID, str] | None:
    """Use the same checked display rendition as the recipient's timeline."""
    source = await _current(db, scope, message_id)
    if source is None or not source.body or source.state not in ("posted", "edited"):
        return None
    return source.message.thread_id, source.body[:160]


async def public_room_message_slot(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    message_id: UUID,
    policy: GatePolicy,
    assignment_id: UUID | None = None,
) -> tuple[int, MessageState] | None:
    """Return the authorized public slot, retaining body-free withdrawals for coarse work cards."""
    if (
        policy.tenant_id != actor.tenant_id
        or policy.surface != "room_text"
        or not policy.matches_ingress_read(policy.version)
    ):
        return None
    source = await _current(
        db,
        _MessageReadScope(actor.tenant_id, actor.org_id, room_id, policy, assignment_id),
        message_id,
    )
    return (source.version, source.state) if source is not None else None


@dataclass(frozen=True, slots=True)
class PreparedPublicPost:
    """A verified source shared only for one delivery. The receiver still checks egress."""

    tenant_id: UUID
    org_id: UUID
    room_id: UUID
    visibility_version: int
    event_id: UUID
    receipt_id: UUID
    sequence: int
    message_id: UUID
    version: int
    created_at: datetime
    author_user_id: UUID
    member_period_id: UUID
    posted_name: str | None = field(repr=False)
    body: str = field(repr=False)


async def prepare_group_public_posts(
    db: AsyncSession,
    actor: OrgContext,
    scope: RoomTimelineScope,
    events: Sequence[UUID],
) -> dict[UUID, PreparedPublicPost]:
    """Load plain public posts in one statement; all other sources use full viewer projection."""
    scope.require_actor(actor)
    if scope.assignment_id is not None or not events:
        return {}
    message, revision, event = RoomMessage, RoomMessageVersion, RoomEvent
    query = _published_versions(actor.tenant_id, actor.org_id, scope.room_id).where(
        event.id.in_(set(events)),
        event.kind == "message.posted",
        event.request_id.is_(None),
        revision.version == 1,
        revision.state == "posted",
        message.thread_id == message.id,
        message.reply_to_message_id.is_(None),
        message.reply_to_result_id.is_(None),
        message.author_room_agent_id.is_(None),
        select(Room.id)
        .where(
            Room.id == scope.room_id,
            Room.org_id == actor.org_id,
            Room.tenant_id == actor.tenant_id,
            Room.deleted_at.is_(None),
            Room.journal_visibility_version == scope.visibility_version,
        )
        .exists(),
        ~select(RoomRequest.id)
        .where(
            RoomRequest.room_id == scope.room_id,
            RoomRequest.message_id == message.id,
        )
        .exists(),
        *(
            ~select(link.id)
            .where(
                link.room_id == scope.room_id,
                link.message_id == message.id,
                link.message_version == revision.version,
            )
            .exists()
            for link in (RoomMessageFile, RoomMessageFileOutput)
        ),
    )
    posts = {}
    for source, current, command, publication in (await db.execute(query)).tuples():
        if (
            current.target_agent_ids
            or current.mentioned_user_ids
            or source.target_agent_ids
            or source.member_period_id is None
            or not _matching_receipt(source, current, command, publication)
            or command.result is None
            or set(command.result) != {"messageId", "threadId", "messageVersion"}
        ):
            continue
        admitted = _admitted_text(source, current, command, publication)
        if admitted is not None and admitted.body is not None:
            posts[publication.id] = PreparedPublicPost(
                actor.tenant_id,
                actor.org_id,
                scope.room_id,
                scope.visibility_version,
                publication.id,
                command.id,
                publication.seq,
                source.id,
                current.version,
                source.created_at,
                source.author_user_id,
                source.member_period_id,
                source.author_name_snapshot,
                admitted.body,
            )
    return posts


async def render_group_public_post(
    actor: OrgContext,
    scope: RoomTimelineScope,
    post: PreparedPublicPost,
) -> RoomTimelineMessage | None:
    """Apply the current viewer's output policy, secret context, author visibility and actions."""
    scope.require_actor(actor)
    if (
        scope.assignment_id is not None
        or (scope.tenant_id, scope.org_id, scope.room_id, scope.visibility_version)
        != (post.tenant_id, post.org_id, post.room_id, post.visibility_version)
        or scope.policy.tenant_id != actor.tenant_id
        or scope.policy.surface != "room_text"
        or not scope.policy.matches_ingress_read(scope.policy.version)
    ):
        return None
    body = await _display_text(scope.policy, post.body)
    if body is None:
        return None
    author = await message_author(
        scope, post.author_user_id, post.member_period_id, post.posted_name
    )
    can_edit, can_delete, can_hide = message_capabilities(
        scope, post.author_user_id, post.member_period_id
    )
    return RoomTimelineMessage(
        id=post.message_id,
        thread_id=post.message_id,
        version=post.version,
        state="posted",
        created_at=post.created_at,
        body=body,
        author=author,
        can_edit=can_edit,
        can_delete=can_delete,
        can_hide=can_hide,
    )
