"""Recover one previously admitted progress prefix for its original requester's detail view."""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_work_audience import RoomRunDetailAudience, require_room_work_audience
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.conversation_gate.stream_text import allows_progressive_text, checked_message_text
from app.exceptions import AppError
from app.models.room_journal import RoomEvent
from app.services.ag_ui_request_digest import ReceiptDigests, ag_ui_request_digest, receipt_digests

if TYPE_CHECKING:
    from app.services.room_run_progress_source import RoomRunProgressSource


@dataclass(frozen=True, slots=True)
class RoomProgressView:
    id: UUID
    version: int
    assignment_id: UUID
    request_id: UUID
    body: str = field(repr=False)


def progress_source_digest(
    actor: OrgContext,
    *,
    room_id: UUID,
    assignment_id: UUID,
    run_id: UUID,
    owner_generation: int,
    source: RoomRunProgressSource,
    policy_version: str,
) -> ReceiptDigests:
    """Bind the checked prefix to its physical source, period's requester and publication policy."""
    canonical = ag_ui_request_digest(
        [
            "room-progress-source.v1",
            str(actor.tenant_id),
            str(actor.org_id),
            str(actor.user_id),
            str(room_id),
            str(assignment_id),
            str(run_id),
            owner_generation,
            str(source.trace_id),
            source.ordinal,
            source.frame,
            source.source_policy_version,
            policy_version,
            source.body,
        ]
    )
    return receipt_digests(actor.tenant_id, canonical, prohibit_original=True)


async def checked_room_progress_text(
    policy: GatePolicy, source: RoomRunProgressSource
) -> str | None:
    """Recheck a native prefix that has already passed the source policy's lookahead."""
    if (
        policy.surface != "room_text"
        or not allows_progressive_text(policy)
        or room_policy_semantic_digest(policy) != source.source_policy_semantic_digest
        or not source.body.strip()
    ):
        return None
    safe = await checked_message_text(policy, source.body, direction="egress")
    return safe if safe == source.body else None


async def read_approved_room_progress(
    db: AsyncSession,
    actor: OrgContext,
    assignment_id: UUID,
    event: RoomEvent,
    policy: GatePolicy,
    *,
    authz: AuthzService | None = None,
) -> RoomProgressView | None:
    from app.models.room_progress import RoomProgressSource
    from app.services.room_run_progress_source import load_room_run_progress_source

    if (
        event.kind != "progress.updated"
        or event.origin_kind != "progress"
        or event.audience != "requester"
        or event.recipient_user_id != actor.user_id
        or event.request_id is None
        or event.assignment_id != assignment_id
        or (event.tenant_id, event.org_id) != (actor.tenant_id, actor.org_id)
        or policy.tenant_id != actor.tenant_id
        or policy.surface != "room_text"
        or not policy.matches_ingress_read(policy.version)
    ):
        return None
    s = RoomProgressSource
    marker = await db.scalar(
        select(s)
        .join(RoomEvent, RoomEvent.id == event.id)
        .where(
            s.room_id == event.room_id,
            s.tenant_id == actor.tenant_id,
            s.org_id == actor.org_id,
            s.request_id == event.request_id,
            s.assignment_id == assignment_id,
            RoomEvent.kind == "progress.updated",
            RoomEvent.origin_kind == "progress",
            RoomEvent.audience == "requester",
            RoomEvent.recipient_user_id == actor.user_id,
            RoomEvent.tenant_id == s.tenant_id,
            RoomEvent.org_id == s.org_id,
            RoomEvent.room_id == s.room_id,
            RoomEvent.request_id == s.request_id,
            RoomEvent.assignment_id == s.assignment_id,
            RoomEvent.origin_id == s.progress_id,
            s.progress_id == event.origin_id,
            RoomEvent.ordinal == s.ordinal,
            s.ordinal == event.ordinal,
            RoomEvent.frame == s.frame,
            s.frame == event.frame,
            RoomEvent.object_version == s.object_version,
            s.object_version == event.object_version,
            RoomEvent.policy_version == s.policy_version,
            s.policy_version == event.policy_version,
        )
    )
    if marker is None or not marker.digest_version.startswith("tenant-hmac-v1:"):
        return None
    try:
        granted = await require_room_work_audience(
            db,
            actor,
            marker.room_id,
            RoomRunDetailAudience(marker.request_id, assignment_id, marker.run_id),
            authz=authz,
        )
        if granted.member_period_id != marker.member_period_id:
            return None
        if (await read_room_publication_policy(db, actor.tenant_id)).version != policy.version:
            raise GateRejected(GateReason.STALE_POLICY)
        source = await load_room_run_progress_source(
            db,
            run_id=marker.run_id,
            assignment_id=assignment_id,
            owner_generation=marker.owner_generation,
            trace_id=marker.trace_id,
            ordinal=marker.ordinal,
            frame=marker.frame,
        )
        if (
            source is None
            or source.trace_id != marker.trace_id
            or source.ordinal != marker.ordinal
            or source.frame != marker.frame
            or source.owner_generation != marker.owner_generation
            or source.source_policy_version != marker.source_policy_version
            or source.source_policy_semantic_digest != marker.policy_semantic_digest
        ):
            return None
        _, proof = progress_source_digest(
            actor,
            room_id=marker.room_id,
            assignment_id=assignment_id,
            run_id=marker.run_id,
            owner_generation=marker.owner_generation,
            source=source,
            policy_version=marker.policy_version,
        ).select(marker.digest_version)
        if not hmac.compare_digest(proof, marker.prefix_digest):
            return None
        body = await checked_room_progress_text(policy, source)
    except AppError as error:
        if error.status in (403, 404, 422):
            return None
        raise
    if body is None:
        return None
    return RoomProgressView(
        marker.progress_id, marker.object_version, assignment_id, marker.request_id, body
    )
