"""Publish room settings to a current member under the company's current output policy."""

from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import (
    authorize_room,
    room_list_candidates,
    room_not_found,
    room_permissions,
    visible_rooms,
)
from app.authz.scoping import org_scoped, private_scope_predicate
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_text import room_text_commands_available
from app.exceptions import AppError
from app.models.room import Room, RoomInstructionVersion, RoomMemberPeriod
from app.models.room_journal import RoomCommandReceipt
from app.schemas.room import RoomDetail, RoomPage, RoomSummary
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.room_file_materials import instruction_file_ids, visible_instruction_file_ids


async def _policy(db: AsyncSession, actor: OrgContext) -> GatePolicy | None:
    try:
        return await read_room_publication_policy(db, actor.tenant_id)
    except GateRejected:
        # Retained room access can still return the envelope when publication is paused.
        return None


def _display_when_off(value: str | None) -> str | None:
    # The Room gate's explicit off policy leaves text unchanged. Protocol secrets
    # and storage references still cannot be published or selected by a search.
    return value if value is not None and not is_private_egress_identifier(value) else None


async def _text(policy: GatePolicy | None, value: str | None) -> str | None:
    if policy is None or (value := _display_when_off(value)) is None:
        return None
    try:
        return await inspect_text(policy, value, direction="egress")
    except GateRejected as exc:
        if exc.reason != GateReason.POLICY_BLOCKED:
            raise
        return None


@dataclass(frozen=True, slots=True)
class _Source:
    summary: RoomSummary
    owner_id: UUID | None
    member_period: UUID | None
    metadata_version: int

    async def publish(self, policy: GatePolicy | None) -> RoomSummary:
        return self.summary.model_copy(
            update={
                "name": await _text(policy, self.summary.name),
                "purpose": await _text(policy, self.summary.purpose),
            }
        )

    def unchanged(self, other: "_Source") -> bool:
        return (
            self.owner_id,
            self.member_period,
            self.metadata_version,
            self.summary.name,
            self.summary.purpose,
            self.summary.archived_at,
        ) == (
            other.owner_id,
            other.member_period,
            other.metadata_version,
            other.summary.name,
            other.summary.purpose,
            other.summary.archived_at,
        )


async def _sources(db: AsyncSession, actor: OrgContext, rooms: Sequence[Room]) -> list[_Source]:
    if not rooms:
        return []
    now = datetime.now(UTC)
    periods = dict(
        (
            await db.execute(
                select(RoomMemberPeriod.room_id, RoomMemberPeriod.id).where(
                    private_scope_predicate(RoomMemberPeriod, actor),
                    RoomMemberPeriod.room_id.in_([room.id for room in rooms]),
                    RoomMemberPeriod.ended_at.is_(None),
                    RoomMemberPeriod.joined_at <= now,
                    or_(RoomMemberPeriod.valid_until.is_(None), RoomMemberPeriod.valid_until > now),
                )
            )
        )
        .tuples()
        .all()
    )
    return [
        _Source(
            RoomSummary.model_validate(room),
            room.user_id,
            periods.get(room.id),
            room.metadata_version,
        )
        for room in rooms
    ]


async def _instruction(
    db: AsyncSession, actor: OrgContext, room_id: UUID
) -> tuple[int, UUID | None, str | None, tuple[UUID, ...]]:
    versions = RoomInstructionVersion
    receipts = RoomCommandReceipt
    row = (
        await db.execute(
            org_scoped(select(versions, receipts), versions, actor)
            .outerjoin(
                receipts,
                (receipts.id == versions.receipt_id) & (receipts.room_id == versions.room_id),
            )
            .where(versions.room_id == room_id)
            .order_by(versions.version.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if row is None:
        return 0, None, None, ()
    version, receipt = row
    if receipt is not None:
        from app.conversation_gate.room_instructions import verify_room_instruction

        files = await instruction_file_ids(
            db,
            tenant_id=actor.tenant_id,
            org_id=actor.org_id,
            room_id=room_id,
            instruction_version_id=version.id,
        )
        try:
            verify_room_instruction(version, receipt, file_version_ids=files)
        except GateRejected:
            pass
        else:
            return version.version, version.id, version.body, files
    return version.version, version.id, None, ()


async def _require_policy(
    db: AsyncSession, actor: OrgContext, inspected: GatePolicy | None
) -> None:
    current = await _policy(db, actor)
    if (inspected.version if inspected else None) != (current.version if current else None):
        raise GateRejected(GateReason.STALE_POLICY)


@asynccontextmanager
async def publish_room_labels(
    db: AsyncSession, actor: OrgContext, names: Sequence[str | None]
) -> AsyncIterator[dict[str | None, str | None]]:
    """Inspect a read snapshot off-connection; the caller rechecks its source before delivery."""
    policy = await _policy(db, actor)
    await db.commit()
    labels = {name: await _text(policy, name) for name in dict.fromkeys(names)}
    yield labels
    await _require_policy(db, actor, policy)


async def room_detail(
    db: AsyncSession, actor: OrgContext, room: Room, authz: AuthzService
) -> RoomDetail:
    room_id = room.id
    [source] = await _sources(db, actor, [room])
    instruction = await _instruction(db, actor, room_id)
    policy = await _policy(db, actor)
    # A remote detector must never occupy a database connection or delay a role change.
    await db.commit()
    summary = await source.publish(policy)
    safe_instruction = await _text(policy, instruction[2])

    current = await authorize_room(db, actor, room_id, authz=authz)
    permissions = await room_permissions(db, actor, current, authz=authz)
    if "can_view" not in permissions:
        raise room_not_found()
    [latest] = await _sources(db, actor, [current])
    if not source.unchanged(latest) or instruction != await _instruction(db, actor, room_id):
        raise GateRejected(GateReason.STALE_POLICY)
    readable_files: tuple[UUID, ...] = ()
    if safe_instruction is not None and instruction[3]:
        visible = await visible_instruction_file_ids(
            db, actor, room_id=room_id, instruction_version_id=instruction[1], authz=authz
        )
        # Return only IDs bound to the same authenticated version as the text.
        readable_files = tuple(file_id for file_id in instruction[3] if file_id in visible)
    await _require_policy(db, actor, policy)
    return RoomDetail.model_validate(
        {
            **summary.model_dump(),
            "location_scope": ag_ui_request_digest(
                [
                    str(value)
                    for value in (
                        actor.tenant_id,
                        actor.org_id,
                        actor.user_id,
                        room_id,
                        latest.member_period,
                    )
                ]
            )
            if latest.member_period
            else None,
            "owner_user_id": current.user_id,
            "permissions": permissions,
            "metadata_version": latest.metadata_version,
            "instructions": safe_instruction,
            "instruction_version": instruction[0],
            "instruction_file_version_ids": readable_files,
            "text_commands_available": policy is not None
            and room_text_commands_available()
            and "can_post" in permissions
            and current.archived_at is None
            and latest.member_period is not None,
        }
    )


async def _page_when_off(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    policy: GatePolicy,
    *,
    term: str,
    archived: bool,
    include_archived: bool,
    offset: int,
    limit: int,
    include_room_id: UUID | None,
) -> RoomPage:
    def matches(room: Room) -> bool:
        return any(
            term in value.casefold()
            for raw in (room.name, room.purpose)
            if (value := _display_when_off(raw))
        )

    # Publication is entirely local for this policy. Filter the exact display
    # values before the batched authorization immediately preceding delivery.
    rows = await visible_rooms(
        db,
        actor,
        archived=archived,
        include_archived=include_archived,
        offset=offset,
        limit=limit + 1,
        matches_display=matches if term else None,
        authz=authz,
    )
    listed = [row.id for row in rows]
    if include_room_id and not archived and include_room_id not in listed:
        try:
            pinned = await authorize_room(db, actor, include_room_id, authz=authz)
        except AppError as exc:
            if exc.status != 404:
                raise
        else:
            if pinned.archived_at is None:
                rows.append(pinned)
    sources = await _sources(db, actor, rows)
    ids = [source.summary.id for source in sources]
    latest = (
        list(
            await db.scalars(
                (await room_list_candidates(db, actor, authz))
                .where(Room.id.in_(ids))
                .execution_options(populate_existing=True)
            )
        )
        if ids
        else []
    )
    snapshots = {source.summary.id: source for source in sources}
    fresh = await _sources(db, actor, latest)
    if len(fresh) != len(sources) or any(
        not row.unchanged(snapshots[row.summary.id]) for row in fresh
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    await _require_policy(db, actor, policy)
    safe = {
        source.summary.id: source.summary.model_copy(
            update={
                "name": _display_when_off(source.summary.name),
                "purpose": _display_when_off(source.summary.purpose),
            }
        )
        for source in sources
    }
    kept = safe.get(include_room_id) if include_room_id else None
    return RoomPage(
        items=[safe[key] for key in listed[:limit]],
        has_more=len(listed) > limit,
        pinned=kept if not archived and kept and kept.archived_at is None else None,
    )


async def room_page(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    *,
    search: str | None,
    archived: bool,
    include_archived: bool,
    offset: int,
    limit: int,
    include_room_id: UUID | None,
) -> RoomPage:
    term = (search or "").strip().casefold()
    accepted: list[RoomSummary] = []
    checked: dict[UUID, _Source] = {}
    after: tuple[datetime, UUID] | None = None
    policy = await _policy(db, actor)
    if policy is not None and policy.mode == "off":
        return await _page_when_off(
            db,
            actor,
            authz,
            policy,
            term=term,
            archived=archived,
            include_archived=include_archived,
            offset=offset,
            limit=limit,
            include_room_id=include_room_id,
        )
    needed = (offset if term else 0) + limit + 1
    batch_size = 50 if term else limit + 1
    while len(accepted) < needed:
        rooms = await visible_rooms(
            db,
            actor,
            archived=archived,
            include_archived=include_archived,
            offset=0 if term else offset,
            limit=batch_size,
            after=after,
            authz=authz,
        )
        sources = await _sources(db, actor, rooms)
        if not sources:
            break
        last = sources[-1].summary
        after = last.last_activity_at, last.id
        await db.commit()
        for source in sources:
            summary = await source.publish(policy)
            if not term or any(
                term in text.casefold() for text in (summary.name, summary.purpose) if text
            ):
                checked[summary.id] = source
                accepted.append(summary)
                if len(accepted) == needed:
                    break
        if not term or len(sources) < batch_size:
            break

    page = accepted[offset:] if term else accepted
    items = page[:limit]
    pinned = next(
        (item for item in items if item.id == include_room_id and item.archived_at is None), None
    )
    if include_room_id and not archived and pinned is None:
        try:
            current = await authorize_room(db, actor, include_room_id, authz=authz)
        except AppError as exc:
            if exc.status != 404:
                raise
        else:
            if current.archived_at is None:
                [source] = await _sources(db, actor, [current])
                await db.commit()
                pinned = await source.publish(policy)
                checked[include_room_id] = source

    # Include skipped matches and the extra match used for has_more. Even their
    # existence is sensitive if access or the approved search terms changed.
    keys = list(checked)
    for i in range(0, len(keys), 100):
        ids = keys[i : i + 100]
        current_rooms = await visible_rooms(
            db,
            actor,
            include_archived=True,
            ids=ids,
            limit=len(ids),
            authz=authz,
        )
        latest_rooms = await _sources(db, actor, current_rooms)
        if len(latest_rooms) != len(ids) or any(
            not checked[row.summary.id].unchanged(row) for row in latest_rooms
        ):
            raise GateRejected(GateReason.STALE_POLICY)
    await _require_policy(db, actor, policy)
    return RoomPage(items=items, pinned=None if archived else pinned, has_more=len(page) > limit)
