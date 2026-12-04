"""Bind a requester's currently displayable source post to one result release, including replays."""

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
from app.models.room_result import RoomAssignmentResult
from app.models.room_work import RoomAssignment, RoomRequest
from app.schemas.room_publish_command import RoomPublish
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_result_projection import authorize_result_preview_source
from app.services.room_timeline_messages import load_current_room_message_source

_KEY = secrets.token_bytes(32)


@dataclass(frozen=True, slots=True)
class CheckedPublishAccess:
    policy: GatePolicy
    signature: bytes = field(repr=False)


type ReleaseRows = tuple[RoomAssignmentResult, RoomAssignment, RoomRequest, UUID]


async def _anchor(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomPublish,
    policy: GatePolicy,
) -> tuple[ReleaseRows, str, bytes]:
    rows = await authorize_result_preview_source(
        db,
        actor,
        room_id,
        command.assignment_id,
        command.result_id,
        authz=authz,
    )
    result, assignment, request, thread_id = rows
    root = await load_current_room_message_source(
        db,
        tenant_id=actor.tenant_id,
        org_id=actor.org_id,
        room_id=room_id,
        message_id=request.message_id,
        assignment_id=assignment.id,
    )
    if root is None or root.body is None or root.state not in {"posted", "edited"}:
        raise room_not_found()
    inputs = [
        "room-result-root/v1",
        str(actor.tenant_id),
        str(actor.org_id),
        str(actor.user_id),
        str(request.member_period_id),
        str(room_id),
        str(thread_id),
        str(request.id),
        str(request.message_id),
        root.version,
        root.body,
        str(result.run_id),
        result.version,
        command.model_dump(by_alias=True, mode="json"),
        policy.version,
    ]
    return rows, root.body, hmac.digest(_KEY, bytes.fromhex(ag_ui_request_digest(inputs)), "sha256")


async def prepare_room_publish_access(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomPublish,
) -> CheckedPublishAccess:
    policy = await read_room_publication_policy(db, actor.tenant_id)
    rows, text, seal = await _anchor(db, actor, authz, room_id, command, policy)
    result = rows[0]
    released_text = None
    if result.approved_receipt_id is not None:
        await db.refresh(result, attribute_names=["approved_body"])
        released_text = result.approved_body
        if not released_text:
            raise room_not_found()
    await db.rollback()
    try:
        if not (await checked_message_text(policy, text, direction="egress")).strip():
            raise room_not_found()
        if (
            released_text is not None
            and not (await checked_message_text(policy, released_text, direction="egress")).strip()
        ):
            raise room_not_found()
    except GateRejected as error:
        if error.status == 422:
            raise room_not_found() from error
        raise
    return CheckedPublishAccess(policy, seal)


async def authorize_room_publish(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: RoomPublish,
    checked: CheckedPublishAccess | None,
) -> ReleaseRows:
    if not isinstance(checked, CheckedPublishAccess):
        raise room_not_found()
    rows, _, seal = await _anchor(db, actor, authz, room_id, command, checked.policy)
    if not hmac.compare_digest(seal, checked.signature):
        raise room_not_found()
    if room_command_held(db, room_id, tenant_id=actor.tenant_id, org_id=actor.org_id):
        await recheck_room_policy(db, actor.tenant_id, checked.policy)
    elif (
        await read_room_publication_policy(db, actor.tenant_id)
    ).version != checked.policy.version:
        raise GateRejected(GateReason.STALE_POLICY)
    return rows
