"""Resolve authors from the room roster and evaluate display fields for this recipient."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import cast, get_args
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_access import agent_object
from app.authz.candidates import candidate_predicate
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.room_access import (
    authorize_room,
    room_not_found,
    room_permissions,
    rooms_multiplayer,
)
from app.authz.room_agent_scope import live_room_agent_predicate, owned_room_agent_predicate
from app.authz.room_execution_actor import require_room_revocations_clear
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.service import AuthzService
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import GatePolicy, read_room_publication_policy
from app.conversation_gate.room_text import room_text_commands_available
from app.feature_settings import ROOM_PROFILE_PHOTOS, effective_setting
from app.models.agent import Agent
from app.models.room import Room, RoomAgent
from app.models.user import User
from app.schemas.auth import AvatarColor
from app.schemas.room_authors import (
    AuthorKind,
    ParticipantKind,
    RoomRosterEntry,
    RoomTimelineAuthor,
)
from app.services.room_membership import room_people


@dataclass(frozen=True, slots=True)
class RoomAuthorDirectory:
    entries: dict[tuple[ParticipantKind, UUID], RoomRosterEntry]
    inspected_names: dict[str, str | None]
    policy_version: str
    member_periods: dict[UUID, UUID]

    @property
    def roster(self) -> list[RoomRosterEntry]:
        return list(self.entries.values())

    def get(self, kind: ParticipantKind, member_id: UUID) -> RoomRosterEntry | None:
        return self.entries.get((kind, member_id))

    async def with_posted_names(
        self, policy: GatePolicy, names: Iterable[str]
    ) -> RoomAuthorDirectory:
        if self.policy_version != policy.version:
            raise GateRejected(GateReason.STALE_POLICY)
        checked = await inspect_display_names(policy, names)
        return replace(self, inspected_names={**self.inspected_names, **checked})

    def author(
        self, kind: AuthorKind, author_id: UUID | None, *, posted_name: str | None = None
    ) -> RoomTimelineAuthor:
        if kind not in ("user", "agent"):
            return RoomTimelineAuthor(kind=kind)
        if author_id is None:
            return RoomTimelineAuthor(kind="unverified")
        entry = self.get(kind, author_id)
        if entry is None:
            return RoomTimelineAuthor(kind="anonymous")
        name = (
            self.inspected_names.get(posted_name, entry.display_name)
            if posted_name
            else entry.display_name
        )
        if not name:
            return RoomTimelineAuthor(kind="anonymous")
        return RoomTimelineAuthor(
            kind=entry.kind,
            id=entry.id,
            display_name=name,
            is_self=entry.is_self,
            current_display_name=entry.display_name if name != entry.display_name else None,
            role_label=entry.role_label,
            owner_display_name=entry.owner_display_name,
            public_suffix=entry.public_suffix,
            avatar_ref=entry.avatar_ref,
            avatar_initials=entry.avatar_initials,
            avatar_color=entry.avatar_color,
        )


async def inspect_display_names(policy: GatePolicy, values: Iterable[str]) -> dict[str, str | None]:
    names: dict[str, str | None] = {}
    for value in dict.fromkeys(values):
        if is_private_egress_identifier(value):
            names[value] = None
            continue
        try:
            names[value] = await inspect_text(policy, value, direction="egress")
        except GateRejected as exc:
            if exc.reason not in (GateReason.POLICY_BLOCKED, GateReason.LIMIT_EXCEEDED):
                raise
            names[value] = None
    return names


async def recheck_display_policy(db: AsyncSession, policy: GatePolicy) -> None:
    current = await read_room_publication_policy(db, policy.tenant_id)
    if current.version != policy.version:
        raise GateRejected(GateReason.STALE_POLICY)


async def _roster_source(
    db: AsyncSession,
    actor: OrgContext,
    room: Room,
    authz: AuthzService,
    permissions: frozenset[str] | None,
    *,
    show_avatars: bool,
) -> tuple[list[RoomRosterEntry], dict[UUID, UUID]]:
    if (room.tenant_id, room.org_id) != (actor.tenant_id, actor.org_id) or room.deleted_at:
        raise room_not_found()
    if permissions is None:
        permissions = frozenset(await room_permissions(db, actor, room, authz=authz))
    await require_room_revocations_clear(db, actor, (f"room:{room.id}",))
    if "can_view" not in permissions:
        raise room_not_found()
    shared = rooms_multiplayer(authz)
    people = await room_people(db, room, include_shared=shared)
    ids = {person.user_id for person in people}
    if actor.user_id not in ids:
        raise room_not_found()
    profile_rows = (
        await db.execute(
            select(
                User.id,
                User.avatar_mode,
                User.avatar_initials,
                User.avatar_color,
                User.avatar_image_path.is_not(None).label("has_image"),
                User.avatar_updated_at,
            ).where(User.id.in_(ids))
        )
    ).all()
    profiles = {row.id: row for row in profile_rows}
    query = (
        select(
            RoomAgent.agent_id_snapshot,
            RoomAgent.role,
            RoomAgent.agent_owner_id_snapshot,
            Agent.name,
            Agent.image_path.is_not(None),
            candidate_predicate(Agent, "agent", actor),
            Agent.updated_at,
            Agent.description,
            RoomAgent.is_team_lead,
        )
        .join(Agent, live_room_agent_predicate())
        .where(
            RoomAgent.room_id == room.id,
            RoomAgent.tenant_id == actor.tenant_id,
            RoomAgent.org_id == actor.org_id,
            RoomAgent.member_kind == "moldy_agent",
        )
        .order_by(RoomAgent.agent_id_snapshot)
    )
    if not shared:
        query = query.where(owned_room_agent_predicate(actor))
    agents = (await db.execute(query)).tuples().all()
    accepts_commands = room.archived_at is None and room_text_commands_available()
    can_post = "can_post" in permissions and accepts_commands
    candidates = [agent_object(row[0]) for row in agents if row[5]]
    runnable = (
        set(
            await authz.filter_visible(
                Principal.for_user(actor),
                "can_run",
                candidates,
                legacy=[agent_object(row[0]) for row in agents if row[2] == actor.user_id],
                consistency="HIGHER_CONSISTENCY",
            )
        )
        if candidates
        and ("can_request" in permissions and accepts_commands or any(row[7] for row in agents))
        else set()
    )

    if show_avatars and (
        any(row.has_image for row in profile_rows) or any(row[4] for row in agents)
    ):
        show_avatars = (await effective_setting(db, ROOM_PROFILE_PHOTOS, actor)).value is True
    owner_names = {p.user_id: p.display_name for p in people}
    entries: list[RoomRosterEntry] = []
    for person in people:
        profile = profiles.get(person.user_id)
        if profile is None:
            continue
        color = (
            cast("AvatarColor", profile.avatar_color)
            if profile.avatar_color in get_args(AvatarColor)
            else "mint"
        )
        initials = profile.avatar_initials if profile.avatar_mode == "initials" else None
        entries.append(
            RoomRosterEntry(
                kind="user",
                id=person.user_id,
                display_name=person.display_name,
                is_self=person.user_id == actor.user_id,
                role_label=person.role,
                can_mention=can_post,
                can_request=False,
                avatar_initials=initials,
                avatar_color=color,
                avatar_ref=_avatar_ref(room.id, "user", person.user_id, profile.avatar_updated_at)
                if show_avatars and profile.has_image and profile.avatar_mode == "image"
                else None,
            )
        )
    for (
        agent_id,
        role,
        owner,
        current_name,
        has_image,
        _,
        image_version,
        description,
        is_team_lead,
    ) in agents:
        entries.append(
            RoomRosterEntry(
                kind="agent",
                id=agent_id,
                display_name=current_name,
                role_label=role,
                is_team_lead=is_team_lead,
                owner_display_name=owner_names.get(owner),
                can_mention=can_post,
                can_request="can_request" in permissions
                and accepts_commands
                and agent_object(agent_id) in runnable,
                description=description if agent_object(agent_id) in runnable else None,
                avatar_color="slate",
                avatar_ref=_avatar_ref(room.id, "agent", agent_id, image_version)
                if show_avatars and has_image
                else None,
            )
        )
    return entries, {p.user_id: p.period_id for p in people if p.period_id is not None}


async def load_room_authors(
    db: AsyncSession,
    actor: OrgContext,
    room: Room,
    authz: AuthzService,
    *,
    posted_names: Iterable[str] = (),
    policy: GatePolicy | None = None,
    permissions: frozenset[str] | None = None,
) -> RoomAuthorDirectory:
    """A timeline supplies a pinned read scope. A standalone read revalidates after inspection."""
    standalone = policy is None
    if policy is None:
        policy = await read_room_publication_policy(db, actor.tenant_id)
    elif (
        policy.tenant_id != actor.tenant_id
        or policy.surface != "room_text"
        or not policy.matches_ingress_read(policy.version)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    room_id = room.id
    show_avatars = policy.mode == "off"
    source, periods = await _roster_source(
        db, actor, room, authz, permissions, show_avatars=show_avatars
    )
    period = None
    if standalone:
        period = await db.scalar(
            room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))
        )
        if period is None:
            raise room_not_found()
        await db.commit()
    names = await inspect_display_names(
        policy,
        [
            *(e.display_name for e in source),
            *(e.avatar_initials for e in source if e.avatar_initials),
            *(e.description for e in source if e.description),
            *posted_names,
        ],
    )
    if standalone:
        current = await authorize_room(db, actor, room_id, authz=authz)
        latest = await _roster_source(db, actor, current, authz, None, show_avatars=show_avatars)
        if period != await db.scalar(
            room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))
        ):
            raise room_not_found()
        if (source, periods) != latest:
            raise GateRejected(GateReason.STALE_POLICY)
        await recheck_display_policy(db, policy)

    entries = [
        entry.model_copy(
            update={
                "display_name": name,
                "description": _one_line(names.get(entry.description))
                if entry.description
                else None,
                "avatar_initials": _public_initials(
                    name, names.get(entry.avatar_initials) if entry.avatar_initials else None
                ),
                "owner_display_name": names.get(entry.owner_display_name)
                if entry.owner_display_name
                else None,
            }
        )
        for entry in source
        if (name := names[entry.display_name])
    ]
    suffixes = _disambiguate(room.id, entries)
    roster: dict[tuple[ParticipantKind, UUID], RoomRosterEntry] = {}
    for entry in entries:
        if suffix := suffixes.get((entry.kind, entry.id)):
            entry = entry.model_copy(update={"public_suffix": suffix})
        roster[(entry.kind, entry.id)] = entry
    return RoomAuthorDirectory(roster, names, policy.version, periods)


def _one_line(description: str | None) -> str | None:
    if description is None:
        return None
    return " ".join(description.split())[:160] or None


def _public_initials(name: str, configured: str | None) -> str | None:
    if configured and len(configured.strip()) in (1, 2) and configured.strip().isprintable():
        return configured.strip().upper()[:2]
    return name.strip()[:1].upper()[:2] or None


def _avatar_ref(
    room_id: UUID, kind: ParticipantKind, member_id: UUID, changed: datetime | None
) -> str:
    path = f"/api/rooms/{room_id}/authors/{kind}/{member_id}/avatar"
    stamp = changed.isoformat() if changed else "legacy"
    version = uuid5(room_id, f"{kind}/{member_id}/{stamp}").hex[:16]
    return f"{path}?v={version}"


def _disambiguate(
    room_id: UUID, entries: list[RoomRosterEntry]
) -> dict[tuple[ParticipantKind, UUID], str]:
    groups: dict[str, list[tuple[ParticipantKind, UUID]]] = defaultdict(list)
    for entry in entries:
        groups[entry.display_name.casefold()].append((entry.kind, entry.id))
    suffixes: dict[tuple[ParticipantKind, UUID], str] = {}
    for group in groups.values():
        if len(group) < 2:
            continue
        tokens = {key: uuid5(room_id, f"{key[0]}/{key[1]}").hex for key in group}
        for length in range(8, 33, 4):
            labels = {key: token[:length] for key, token in tokens.items()}
            if len(set(labels.values())) == len(group):
                suffixes.update(labels)
                break
        else:
            for rank, key in enumerate(sorted(group), 1):
                suffixes[key] = f"{tokens[key][:8]}-{rank}"
    return suffixes
