"""Batch live recipients within one Room. Permissions are never cached across checks."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Mapping, Sequence
from contextlib import contextmanager
from contextvars import Context
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import or_, select

from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.principal import Principal
from app.authz.revocation_overlay import blocked_objects
from app.authz.room_access import rooms_multiplayer
from app.authz.room_membership import (
    ROOM_ROLE_ORDER,
    room_member_paths,
    source_confirmed,
)
from app.conversation_gate.policy import read_room_publication_policy
from app.conversation_gate.room_delivery import room_policy_semantic_digest
from app.database import tenant_session
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, effective_setting
from app.models.authz import AuthzRevocation
from app.models.room import Room, RoomMemberPeriod
from app.models.user import User
from app.services.room_timeline_detail_guard import RoomDetailHint, room_detail_hints
from app.services.room_timeline_roster_guard import (
    read_room_roster_guard,
    room_roster_hint,
    roster_guard_snapshot,
)
from app.services.room_timeline_stream import RoomStreamKey, RoomStreamMember
from app.services.room_timeline_stream_capacity import RoomStreamCapacity

if TYPE_CHECKING:
    from collections.abc import Iterator

    from sqlalchemy.ext.asyncio import AsyncSession

    from app.services.room_timeline_projection import TimelineScope

DENIED = "AG_UI_READ_DENIED"
RESET = "AG_UI_SNAPSHOT_REQUIRED"
UNAVAILABLE = "AG_UI_READ_UNAVAILABLE"
_log = logging.getLogger(__name__)
type FrameChecks = dict[RoomStreamMember, list[asyncio.Future[str | None]]]
_FRAME_BATCH_SECONDS = 0.012


@dataclass(slots=True)
class _FrameBatch:
    waiting: FrameChecks = field(default_factory=dict)
    deadline: float = 0.0


@dataclass(frozen=True, slots=True)
class TimelineViewer:
    actor: OrgContext
    scope: TimelineScope
    expires_at: int
    roster_hint: str | None
    detail_hint: RoomDetailHint | None = None
    policy_identity: tuple[str, str] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.scope.require_actor(self.actor)
        object.__setattr__(
            self,
            "policy_identity",
            (self.scope.policy_version, room_policy_semantic_digest(self.scope.policy)),
        )


async def _live_roles(
    db: AsyncSession, key: RoomStreamKey, users: set[UUID], *, multiplayer: bool
) -> dict[UUID, tuple[UUID, str, bool]]:
    stamp = datetime.now(UTC)
    paths = room_member_paths(
        key.tenant_id, key.org_id, stamp, room_id=key.room_id, include_shared=multiplayer
    ).subquery()
    period = RoomMemberPeriod
    query = (
        select(
            paths.c.user_id,
            paths.c.role,
            paths.c.source,
            paths.c.source_id,
            period.id,
            period.confirmed_sources,
            User.is_super_user,
        )
        .join_from(paths, period, period.user_id == paths.c.user_id)
        .join(User, User.id == paths.c.user_id)
        .where(
            paths.c.user_id.in_(users),
            period.room_id == key.room_id,
            period.tenant_id == key.tenant_id,
            period.org_id == key.org_id,
            period.joined_at <= stamp,
            period.ended_at.is_(None),
            or_(period.valid_until.is_(None), period.valid_until > stamp),
        )
    )
    found: dict[UUID, tuple[UUID, str, bool]] = {}
    for user, role, source, source_id, period_id, confirmed, operator in await db.execute(query):
        if multiplayer and not source_confirmed(confirmed or {}, source, source_id, stamp):
            continue
        previous = found.get(user)
        if previous is None or ROOM_ROLE_ORDER.index(role) < ROOM_ROLE_ORDER.index(previous[1]):
            found[user] = period_id, role, operator
    return found


class RoomTimelineAudience:
    def __init__(self, capacity: RoomStreamCapacity) -> None:
        self.capacity = capacity
        self._viewers: dict[UUID, TimelineViewer] = {}
        self._waiting: dict[RoomStreamKey, _FrameBatch] = {}
        self._checks: set[asyncio.Task[None]] = set()

    @contextmanager
    def register(self, member: RoomStreamMember, viewer: TimelineViewer) -> Iterator[None]:
        if (
            member.user_id != viewer.actor.user_id
            or member.assignment_id != viewer.scope.assignment_id
            or member.subscription_id in self._viewers
        ):
            raise ValueError("Room subscription identity mismatch")
        self._viewers[member.subscription_id] = viewer
        try:
            yield
        finally:
            self._viewers.pop(member.subscription_id, None)

    async def batch(
        self,
        key: RoomStreamKey,
        members: Sequence[RoomStreamMember],
        *,
        transmitting: bool = False,
    ) -> Mapping[UUID, str | None]:
        # The hub (or the frame coalescer below) owns one short database slot.
        audience = {
            member.subscription_id: viewer
            for member in members
            if (viewer := self._viewers.get(member.subscription_id)) is not None
            and viewer.actor.user_id == member.user_id
            and viewer.scope.room_id == key.room_id
            and viewer.actor.tenant_id == key.tenant_id
            and viewer.actor.org_id == key.org_id
            and viewer.expires_at > time.time()
        }
        result: dict[UUID, str | None] = {member.subscription_id: DENIED for member in members}
        if not audience:
            return result
        authz = current_authz()
        multiplayer = rooms_multiplayer(authz)
        principals = {
            viewer.actor: Principal.for_user(viewer.actor) for viewer in audience.values()
        }
        obj = f"room:{key.room_id}"
        checks = {
            (p, permission, obj)
            for p in principals.values()
            for permission in ("can_view", "can_post")
        }
        detail_ids: set[UUID] = set()
        objects = {obj}
        for viewer in audience.values():
            if viewer.scope.assignment_id is not None:
                detail_ids.add(viewer.scope.assignment_id)
                if viewer.detail_hint is not None:
                    p, agent = principals[viewer.actor], f"agent:{viewer.detail_hint.agent}"
                    objects.add(agent)
                    checks.update(((p, "can_request", obj), (p, "can_run", agent)))
        rights = (
            await authz.permitted_checks(list(checks), consistency="HIGHER_CONSISTENCY")
            if multiplayer
            else checks
        )
        representative = next(iter(audience.values())).actor
        async with tenant_session(representative) as db:
            await roster_guard_snapshot(db)
            hint, allowed = await read_room_roster_guard(db, key, multiplayer=multiplayer)
            details = await room_detail_hints(db, key, detail_ids)
            if hint is None:
                allowed = await _live_roles(
                    db, key, {v.actor.user_id for v in audience.values()}, multiplayer=multiplayer
                )
            markers = (
                (
                    await db.execute(
                        select(
                            AuthzRevocation.scope, AuthzRevocation.subject, AuthzRevocation.object
                        ).where(
                            AuthzRevocation.tenant_id == key.tenant_id,
                            AuthzRevocation.org_id == key.org_id,
                            AuthzRevocation.finalized_at.is_(None),
                            or_(
                                AuthzRevocation.object.in_(objects),
                                AuthzRevocation.subject.in_(
                                    [f"user:{v.actor.user_id}" for v in audience.values()]
                                ),
                            ),
                        )
                    )
                )
                .tuples()
                .all()
            )
            room = await db.get(Room, key.room_id)
            if (
                room is None
                or room.deleted_at
                or room.org_id != key.org_id
                or room.tenant_id != key.tenant_id
            ):
                return result
            setting = await effective_setting(db, PROJECTS_ROOMS, representative)
            if setting.reason == "operator_stop":
                return result
            policy = await read_room_publication_policy(db, key.tenant_id)
            policy_identity = (policy.version, room_policy_semantic_digest(policy))
            for ident, viewer in audience.items():
                who, scope = viewer.actor, viewer.scope
                current = allowed.get(who.user_id)
                if current is None or current[2] != who.is_super_user:
                    continue
                p = principals[who]
                detail = details.get(scope.assignment_id) if scope.assignment_id else None
                targets = (obj, f"agent:{detail.agent}") if detail else (obj,)
                if blocked_objects(markers, p, targets):
                    result[ident] = UNAVAILABLE
                    continue
                if (p, "can_view", obj) not in rights:
                    continue
                if (
                    detail
                    and detail == viewer.detail_hint
                    and (
                        (detail.requester, detail.period) != (who.user_id, current[0])
                        or (not multiplayer and detail.owner != who.user_id)
                        or (p, "can_request", obj) not in rights
                        or (p, "can_run", f"agent:{detail.agent}") not in rights
                    )
                ):
                    continue
                if (
                    current[:2] != (scope.period_id, scope.role)
                    or viewer.policy_identity != policy_identity
                    or scope.visibility_version != room.journal_visibility_version
                    or scope.archived != (room.archived_at is not None)
                    or scope.writable
                    != (
                        setting.value is True
                        and room.archived_at is None
                        and (p, "can_post", obj) in rights
                    )
                ):
                    result[ident] = RESET
                    continue
                result[ident] = None
        # Only the recipient's projected digest can invalidate a subscription. Raw
        # directory inputs can also change while every public author stays identical.
        from app.services.room_timeline_projection import timeline_scope

        decisions: dict[
            tuple[OrgContext, UUID | None, str],
            tuple[str | None, str | None, RoomDetailHint | None],
        ] = {}
        for ident, viewer in audience.items():
            assignment = viewer.scope.assignment_id
            # An enforced disclosure detector is a live dependency outside the database.
            # Before sending private content its public root must pass that detector anew.
            detail_clean = assignment is None or (
                viewer.detail_hint is not None
                and viewer.detail_hint == details.get(assignment)
                and not (transmitting and viewer.scope.policy.mode != "off")
            )
            if result[ident] is not None or (
                detail_clean and hint is not None and viewer.roster_hint == hint
            ):
                continue
            cohort = (viewer.actor, viewer.scope.assignment_id, viewer.scope.visibility_digest)
            if cohort not in decisions:
                try:
                    async with tenant_session(viewer.actor) as db:
                        await roster_guard_snapshot(db)
                        current_hint = await room_roster_hint(db, key, multiplayer=multiplayer)
                        current_detail = (
                            (await room_detail_hints(db, key, (assignment,))).get(assignment)
                            if assignment
                            else None
                        )
                        fresh = await timeline_scope(
                            db,
                            viewer.actor,
                            room_id=key.room_id,
                            assignment_id=viewer.scope.assignment_id,
                            authz=authz,
                        )
                    denial = (
                        None if fresh.visibility_digest == viewer.scope.visibility_digest else RESET
                    )
                    decisions[cohort] = denial, current_hint, current_detail
                except AppError as error:
                    denial = DENIED if error.status in (401, 403, 404) else UNAVAILABLE
                    decisions[cohort] = denial, None, None
            result[ident], verified_hint, verified_detail = decisions[cohort]
            if (
                result[ident] is None
                and self._viewers.get(ident) is viewer
                and (viewer.roster_hint, viewer.detail_hint) != (verified_hint, verified_detail)
            ):
                self._viewers[ident] = replace(
                    viewer, roster_hint=verified_hint, detail_hint=verified_detail
                )
        return result

    async def for_frame(self, key: RoomStreamKey, member: RoomStreamMember) -> str | None:
        loop = asyncio.get_running_loop()
        future = loop.create_future()
        group = self._waiting.get(key)
        start = group is None
        if group is None:
            group = self._waiting[key] = _FrameBatch()
        if not group.waiting:
            group.deadline = loop.time() + _FRAME_BATCH_SECONDS
        group.waiting.setdefault(member, []).append(future)
        if start:
            task = asyncio.create_task(self._flush(key, group), context=Context())
            self._checks.add(task)

            def finished(task: asyncio.Task[None]) -> None:
                self._checks.discard(task)
                if self._waiting.get(key) is group:
                    self._waiting.pop(key)
                self._resolve(group.waiting, {})

            task.add_done_callback(finished)
        return await future

    @staticmethod
    def _resolve(waiting: FrameChecks, answers: Mapping[UUID, str | None]) -> None:
        for member, futures in waiting.items():
            for future in futures:
                if not future.done():
                    future.set_result(answers.get(member.subscription_id, UNAVAILABLE))

    async def _flush(self, key: RoomStreamKey, group: _FrameBatch) -> None:
        try:
            while group.waiting:
                # Collect arrivals from distinct connection phases, including time spent
                # waiting for a DB slot. Seal the cohort before starting the actual decision.
                await asyncio.sleep(max(0, group.deadline - asyncio.get_running_loop().time()))
                await self.capacity.before_fanout(len(group.waiting))
                async with self.capacity.database():
                    waiting, group.waiting = group.waiting, {}
                    answers: Mapping[UUID, str | None] = {}
                    try:
                        members = tuple(
                            m for m, fs in waiting.items() if any(not f.done() for f in fs)
                        )
                        if members:
                            answers = await self.batch(key, members, transmitting=True)
                    except Exception as error:
                        _log.warning(
                            "Room frame authorization unavailable (%s)", type(error).__name__
                        )
                    finally:
                        self._resolve(waiting, answers)
        except Exception as error:
            _log.warning("Room frame batch unavailable (%s)", type(error).__name__)
        finally:
            if self._waiting.get(key) is group:
                self._waiting.pop(key)
            self._resolve(group.waiting, {})
