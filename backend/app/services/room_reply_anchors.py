"""Authorize a public reply target before inspection and again in the writing transaction."""

from dataclasses import dataclass, field
from hashlib import sha256
from hmac import compare_digest, digest
from secrets import token_bytes
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import room_command_held
from app.authz.room_access import authorize_room, room_not_found
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_text import recheck_room_policy
from app.conversation_gate.stream_text import checked_message_text
from app.exceptions import ConflictError
from app.schemas.room_message_commands import RoomPost
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_result_projection import load_public_result_reply_source
from app.services.room_timeline_messages import load_current_room_message_source

_KEY = token_bytes(32)


@dataclass(frozen=True, slots=True)
class _Source:
    id: UUID
    thread_id: UUID
    version: int
    is_result: bool
    body: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class CheckedReply:
    thread_id: UUID
    is_result: bool
    policy: GatePolicy = field(repr=False)
    signature: bytes = field(repr=False)


async def _human(
    db: AsyncSession, actor: OrgContext, room_id: UUID, message_id: UUID
) -> _Source | None:
    post = await load_current_room_message_source(
        db, tenant_id=actor.tenant_id, org_id=actor.org_id, room_id=room_id, message_id=message_id
    )
    if post is None or post.state not in ("posted", "edited") or not post.body:
        return None
    return _Source(post.message.id, post.message.thread_id, post.version, False, post.body)


async def _sources(
    db: AsyncSession, actor: OrgContext, room_id: UUID, target: UUID, authz: AuthzService
) -> tuple[_Source, ...]:
    source = await _human(db, actor, room_id, target)
    if source is None:
        result = await load_public_result_reply_source(db, actor, room_id, target, authz=authz)
        if result is None:
            raise room_not_found()
        source = _Source(result.id, result.thread_id, result.version, True, result.body)
    if source.thread_id == source.id:
        return (source,)
    # A receipt also discloses the root thread UUID. Its public row has a distinct
    # rendition and policy decision from the selected reply or agent result.
    root = await _human(db, actor, room_id, source.thread_id)
    if root is None or root.id != root.thread_id:
        raise room_not_found()
    return source, root


def _seal(
    actor: OrgContext,
    room_id: UUID,
    command: RoomPost,
    period_id: UUID,
    policy: GatePolicy,
    sources: tuple[_Source, ...],
) -> bytes:
    canonical = ag_ui_request_digest(
        [
            "room-reply-v1",
            str(actor.tenant_id),
            str(actor.org_id),
            str(room_id),
            str(actor.user_id),
            str(period_id),
            str(command.client_request_id),
            str(command.reply_to_message_id),
            policy.version,
            [
                [
                    str(s.id),
                    str(s.thread_id),
                    s.version,
                    s.is_result,
                    sha256(s.body.encode()).hexdigest(),
                ]
                for s in sources
            ],
        ]
    )
    return digest(_KEY, bytes.fromhex(canonical), "sha256")


async def prepare_reply_anchor(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, command: RoomPost
) -> CheckedReply | None:
    if command.reply_to_message_id is None:
        return None
    from app.services.room_message_command_access import command_period

    await authorize_room(db, actor, room_id, "can_post", authz=authz)
    period_id = await command_period(db, actor, room_id, authz)
    sources = await _sources(db, actor, room_id, command.reply_to_message_id, authz)
    policy = await read_room_publication_policy(db, actor.tenant_id)
    await db.rollback()
    try:
        for source in sources:
            if not (await checked_message_text(policy, source.body, direction="egress")).strip():
                raise room_not_found()
    except GateRejected as exc:
        if exc.status == 422:
            raise room_not_found() from exc
        raise
    return CheckedReply(
        sources[0].thread_id,
        sources[0].is_result,
        policy,
        _seal(actor, room_id, command, period_id, policy, sources),
    )


async def recheck_reply_anchor(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomPost,
    period_id: UUID,
    checked: CheckedReply | None,
) -> CheckedReply:
    """Require the same current source, recipient grant, period and output policy."""
    if checked is None or command.reply_to_message_id is None:
        raise room_not_found()
    sources = await _sources(db, actor, room_id, command.reply_to_message_id, authz)
    if room_command_held(db, room_id, tenant_id=actor.tenant_id, org_id=actor.org_id):
        await recheck_room_policy(db, actor.tenant_id, checked.policy)
    elif (
        await read_room_publication_policy(db, actor.tenant_id)
    ).version != checked.policy.version:
        raise GateRejected(GateReason.STALE_POLICY)
    if (checked.thread_id, checked.is_result) != (
        sources[0].thread_id,
        sources[0].is_result,
    ) or not compare_digest(
        checked.signature, _seal(actor, room_id, command, period_id, checked.policy, sources)
    ):
        raise ConflictError(
            "ROOM_REPLY_TARGET_CHANGED", "답글 대상이 변경되었습니다. 다시 확인해 주세요."
        )
    return checked
