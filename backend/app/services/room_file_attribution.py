"""Project approved file provenance through the current reader's Room author and work scopes."""

from collections.abc import Sequence
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_agent_scope import live_room_agent_predicate
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import read_room_publication_policy
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.room import RoomAgent, RoomFileVersion, RoomMemberPeriod
from app.models.room_file import RoomFilePublication
from app.models.room_journal import RoomCommandReceipt
from app.models.room_work import RoomAssignment, RoomRequest
from app.schemas.room_authors import RoomTimelineAuthor
from app.schemas.room_files import RoomPublishedFileView
from app.services.room_authors import load_room_authors
from app.services.room_file_access import access_file_room, file_revoke_capability, file_view
from app.services.room_timeline_work_scope import authorize_assignment_detail

type FilePair = tuple[RoomFileVersion, RoomFilePublication]
type Origin = tuple[RoomFileVersion, RoomFilePublication, RoomCommandReceipt]


def _original_id(receipt: RoomCommandReceipt, version: RoomFileVersion) -> UUID | None:
    if receipt.operation != "room_rename_file":
        return version.id
    value = (receipt.result or {}).get("attributionFileVersionId")
    if isinstance(value, str):
        try:
            return UUID(value)
        except ValueError:
            pass
    return None


async def _origins(
    db: AsyncSession, actor: OrgContext, room_id: UUID, pairs: Sequence[FilePair]
) -> dict[UUID, Origin]:
    f, p, r = RoomFileVersion, RoomFilePublication, RoomCommandReceipt
    receipts = {
        row.id: row
        for row in await db.scalars(
            select(r).where(
                r.id.in_(record.receipt_id for _, record in pairs),
                r.room_id == room_id,
                r.org_id == actor.org_id,
                r.tenant_id == actor.tenant_id,
            )
        )
    }
    origin_ids: dict[UUID, UUID] = {}
    for file, record in pairs:
        receipt = receipts.get(record.receipt_id)
        if receipt is not None and (key := _original_id(receipt, file)) is not None:
            origin_ids[file.id] = key
    if not origin_ids:
        return {}
    rows = (
        await db.execute(
            select(f, p, r)
            .join(p, p.id == f.id)
            .join(r, r.id == p.receipt_id)
            .where(
                f.id.in_(set(origin_ids.values())),
                *(t.room_id == room_id for t in (f, p, r)),
                *(t.tenant_id == actor.tenant_id for t in (f, p, r)),
                *(t.org_id == actor.org_id for t in (f, p, r)),
                r.operation.in_(("room_register_file", "room_publish_file")),
            )
        )
    ).tuples()
    sources = {file.id: (file, publication, receipt) for file, publication, receipt in rows}
    origins = {}
    for file, record in pairs:
        original_id = origin_ids.get(file.id)
        original = sources.get(original_id) if original_id else None
        if original is None:
            continue
        version, publication, receipt = original
        if (
            version.file_id == file.file_id
            and version.version <= file.version
            and publication.sha256 == record.sha256
            and receipt.actor_user_id == publication.approved_by
            and (publication.source_assignment_id is not None)
            == (receipt.operation == "room_publish_file")
        ):
            origins[file.id] = original
    return origins


async def attribution_version_id(
    db: AsyncSession,
    actor: OrgContext,
    *,
    version: RoomFileVersion,
    publication: RoomFilePublication,
) -> UUID:
    """A server-side rename preserves the original attribution without following a chain."""
    origin = (await _origins(db, actor, version.room_id, [(version, publication)])).get(version.id)
    if origin is None:
        raise room_not_found()
    return origin[0].id


async def published_file_views(
    db: AsyncSession,
    actor: OrgContext,
    *,
    room_id: UUID,
    pairs: Sequence[FilePair],
    authz: AuthzService | None = None,
) -> list[RoomPublishedFileView]:
    scope = (actor.tenant_id, actor.org_id, room_id)
    pairs = [
        (file, record)
        for file, record in pairs
        if file.id == record.id
        and (file.tenant_id, file.org_id, file.room_id) == scope
        and (record.tenant_id, record.org_id, record.room_id) == scope
        and file.revoked_at is None
    ]
    if not pairs:
        return []
    service = authz or current_authz()
    room, period = await access_file_room(db, actor, room_id, "can_view", authz=service)
    revoke = await file_revoke_capability(db, actor, room_id, authz=service)
    origins = await _origins(db, actor, room_id, pairs)
    assignment_ids = {
        p.source_assignment_id for _, p, _ in origins.values() if p.source_assignment_id
    }
    a, q = RoomAssignment, RoomRequest
    agents: dict[UUID, UUID | None] = {}
    allowed: set[UUID] = set()
    directory = await load_room_authors(db, actor, room, service)
    if assignment_ids:
        assignments = await db.execute(
            select(a.id, a.agent_id, q.requester_user_id)
            .join(q, q.id == a.request_id)
            .where(
                a.id.in_(assignment_ids),
                *(t.room_id == room_id for t in (a, q)),
                *(t.tenant_id == actor.tenant_id for t in (a, q)),
                *(t.org_id == actor.org_id for t in (a, q)),
            )
        )
        for assignment_id, agent_id, requester in assignments:
            agents[assignment_id] = agent_id
            if requester != actor.user_id:
                continue
            try:
                await authorize_assignment_detail(db, actor, room_id, assignment_id, service)
            except AppError as exc:
                if exc.status not in (403, 404):
                    raise
            else:
                allowed.add(assignment_id)
    _, current_period = await access_file_room(db, actor, room_id, "can_view", authz=service)
    if current_period != period:
        raise room_not_found()
    if (
        await read_room_publication_policy(db, actor.tenant_id)
    ).version != directory.policy_version:
        raise GateRejected(GateReason.STALE_POLICY)
    # The requester can retain file access while the uploader leaves and rejoins.
    periods = {
        receipt.member_period_id for _, _, receipt in origins.values() if receipt.member_period_id
    }
    still_present = (
        set(
            await db.scalars(
                select(RoomMemberPeriod.id).where(
                    RoomMemberPeriod.id.in_(periods),
                    RoomMemberPeriod.room_id == room_id,
                    RoomMemberPeriod.tenant_id == actor.tenant_id,
                    RoomMemberPeriod.org_id == actor.org_id,
                    RoomMemberPeriod.ended_at.is_(None),
                    or_(
                        RoomMemberPeriod.valid_until.is_(None),
                        RoomMemberPeriod.valid_until > datetime.now(UTC),
                    ),
                )
            )
        )
        if periods
        else set()
    )
    live_agents = (
        set(
            await db.scalars(
                select(RoomAgent.agent_id)
                .join(Agent, live_room_agent_predicate())
                .where(
                    RoomAgent.room_id == room_id,
                    RoomAgent.tenant_id == actor.tenant_id,
                    RoomAgent.org_id == actor.org_id,
                    RoomAgent.agent_id.in_([agent for agent in agents.values() if agent]),
                )
            )
        )
        if agents
        else set()
    )
    result = []
    for file, record in pairs:
        origin = origins.get(file.id)
        assignment_id = origin[1].source_assignment_id if origin else None
        author: RoomTimelineAuthor | None = None
        if assignment_id is not None:
            if (agent := agents.get(assignment_id)) is not None and agent in live_agents:
                author = directory.author("agent", agent)
            else:
                allowed.discard(assignment_id)
        elif origin is not None:
            receipt = origin[2]
            if (
                receipt.member_period_id in still_present
                and directory.member_periods.get(receipt.actor_user_id) == receipt.member_period_id
            ):
                author = directory.author("user", receipt.actor_user_id)
        result.append(
            RoomPublishedFileView(
                **file_view(file, record.sha256).model_dump(),
                source_kind="shared_result" if assignment_id else "reference",
                author=author,
                related_assignment_id=assignment_id if assignment_id in allowed else None,
                can_revoke=revoke.allows(record.approved_by),
            )
        )
    return result
