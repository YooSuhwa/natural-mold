"""A private answer receipt can disclose only a currently visible assignment origin."""

import hmac
import secrets
from dataclasses import dataclass, field
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import room_command_held
from app.authz.room_access import room_not_found
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_text import recheck_room_policy
from app.conversation_gate.stream_text import checked_message_text
from app.schemas.room_answer_command import RoomAnswer
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_answer_source import answer_target
from app.services.room_timeline_messages import load_current_room_message_source

_KEY = secrets.token_bytes(32)


@dataclass(frozen=True, slots=True)
class CheckedAnswerAccess:
    policy: GatePolicy
    signature: bytes = field(repr=False)


async def _anchor(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomAnswer,
    policy: GatePolicy,
) -> tuple[UUID, str, bytes]:
    target = await answer_target(db, actor, authz, room_id, command.assignment_id, command.wait_id)
    if target.wait.kind == "connection":
        from app.agent_runtime.room_news_connection import require_news_receipt_access

        await require_news_receipt_access(
            db,
            actor,
            wait_id=target.wait.id,
            run_id=target.wait.run_id,
            assignment_id=command.assignment_id,
            room_id=room_id,
            authz=authz,
        )
    post = await load_current_room_message_source(
        db,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=room_id,
        message_id=target.request.message_id,
        assignment_id=target.assignment.id,
    )
    if post is None or post.body is None or post.state not in ("posted", "edited"):
        raise room_not_found()
    canonical = ag_ui_request_digest(
        [
            "room.answer.access.v1",
            str(actor.tenant_id),
            str(actor.org_id),
            str(actor.user_id),
            str(target.period_id),
            str(room_id),
            str(target.request.id),
            str(target.request.message_id),
            str(command.client_request_id),
            str(command.wait_id),
            str(command.assignment_id),
            post.version,
            post.body,
            policy.version,
        ]
    )
    return target.period_id, post.body, hmac.digest(_KEY, bytes.fromhex(canonical), "sha256")


async def prepare_room_answer_access(
    db: AsyncSession, actor: OrgContext, authz: AuthzService, room_id: UUID, command: RoomAnswer
) -> CheckedAnswerAccess:
    policy = await read_room_publication_policy(db, actor.tenant_id)
    _, body, signature = await _anchor(db, actor, authz, room_id, command, policy)
    await db.rollback()
    try:
        if not (await checked_message_text(policy, body, direction="egress")).strip():
            raise room_not_found()
    except GateRejected as exc:
        if exc.status == 422:
            raise room_not_found() from None
        raise
    return CheckedAnswerAccess(policy, signature)


async def authorize_room_answer(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomAnswer,
    *,
    checked: CheckedAnswerAccess | None,
) -> UUID:
    if checked is None:
        raise room_not_found()
    period, _, signature = await _anchor(db, actor, authz, room_id, command, checked.policy)
    if not hmac.compare_digest(signature, checked.signature):
        raise room_not_found()
    if room_command_held(db, room_id, org_id=actor.org_id, tenant_id=actor.tenant_id):
        await recheck_room_policy(db, actor.tenant_id, checked.policy)
    elif (
        await read_room_publication_policy(db, actor.tenant_id)
    ).version != checked.policy.version:
        raise GateRejected(GateReason.STALE_POLICY)
    return period
