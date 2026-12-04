"""A quiet subscription must discard stale public authors without signaling private changes."""

import asyncio
import time
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from PIL import Image
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app import database
from app.authz.fake import FakeAuthz
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.config import settings
from app.feature_settings import ROOM_PROFILE_PHOTOS, with_feature
from app.models.authz import AuthzOutbox, ResourceGrant
from app.models.organization import Organization, Tenant
from app.models.user import User
from app.services import room_timeline_audience as audience_module
from app.services import room_timeline_projection as projection
from app.services.room_timeline_audience import (
    RESET,
    UNAVAILABLE,
    RoomTimelineAudience,
    TimelineViewer,
)
from app.services.room_timeline_roster_guard import read_room_roster_guard, room_roster_hint
from app.services.room_timeline_stream import RoomStreamKey, RoomStreamMember
from app.services.room_timeline_stream_capacity import RoomStreamCapacity
from tests.authz.d04_support import allow
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import make_direct_work


async def test_room_profile_color_initials_image_version_and_policy_are_live_inputs(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db)
    actor, agent = work.actor, work.agents[0]
    user = await db.get_one(User, actor.user_id)
    tenant = await db.get_one(Tenant, actor.tenant_id)
    org = await db.get_one(Organization, actor.org_id)
    key = RoomStreamKey(actor.tenant_id, actor.org_id, work.room.id)
    await db.execute(update(AuthzOutbox).values(processed_at=datetime.now(UTC)))
    await db.commit()

    async def capture() -> str:
        await db.flush()
        hint = await room_roster_hint(db, key, multiplayer=True)
        assert hint is not None
        return hint

    hints = [await capture()]
    user.avatar_initials = "NM"
    hints.append(await capture())
    user.avatar_color = "indigo"
    hints.append(await capture())
    user.avatar_image_path = "profile/current.webp"
    hints.append(await capture())
    user.avatar_updated_at = datetime.now(UTC)
    hints.append(await capture())
    agent.image_path = "avatar/latest.webp"
    hints.append(await capture())
    agent.updated_at = datetime.now(UTC) + timedelta(seconds=3)
    hints.append(await capture())
    tenant.settings = with_feature(tenant.settings, ROOM_PROFILE_PHOTOS, True)
    hints.append(await capture())
    org.settings = with_feature(org.settings, ROOM_PROFILE_PHOTOS, False)
    hints.append(await capture())
    assert len(set(hints)) == len(hints)


async def test_disabling_room_photos_resets_open_view_and_old_versioned_image_returns_404(
    db: AsyncSession,
    client: AsyncClient,
    test_app: FastAPI,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "user_avatar_dir", str(tmp_path))
    work = await make_direct_work(db)
    actor = work.actor
    user = await db.get_one(User, actor.user_id)
    file = tmp_path / str(user.id) / "avatar.webp"
    file.parent.mkdir()
    Image.new("RGB", (40, 40)).save(file, "WEBP")
    user.avatar_mode, user.avatar_image_path = "image", str(file)
    user.avatar_updated_at = datetime.now(UTC)
    tenant = await db.get_one(Tenant, actor.tenant_id)
    org = await db.get_one(Organization, actor.org_id)
    org.settings = with_feature(org.settings, ROOM_PROFILE_PHOTOS, True)
    tenant.settings = with_feature(tenant.settings, ROOM_PROFILE_PHOTOS, True)
    await db.commit()
    monkeypatch.setitem(test_app.dependency_overrides, get_authz, lambda: work.authz)
    monkeypatch.setattr(audience_module, "current_authz", lambda: work.authz)
    key = RoomStreamKey(actor.tenant_id, actor.org_id, work.room.id)
    scope = await projection.timeline_scope(db, actor, room_id=key.room_id, authz=work.authz)
    entry = scope.directory.get("user", actor.user_id)
    assert entry and entry.avatar_ref and "?v=" in entry.avatar_ref
    assert (await client.get(entry.avatar_ref)).status_code == 200
    hint = await room_roster_hint(db, key, multiplayer=True)
    audience = RoomTimelineAudience(RoomStreamCapacity())
    tab = RoomStreamMember(uuid4(), actor.user_id)
    with audience.register(tab, TimelineViewer(actor, scope, int(time.time()) + 120, hint)):
        assert await audience.for_frame(key, tab) is None
        tenant.settings = with_feature(tenant.settings, ROOM_PROFILE_PHOTOS, False)
        await db.commit()
        assert await audience.for_frame(key, tab) == RESET
        assert (await client.get(entry.avatar_ref)).status_code == 404


async def test_confirmation_and_agent_grant_expiry_change_the_hint_without_a_write(
    db: AsyncSession,
) -> None:
    work = await make_direct_work(db)
    actor = work.actor
    key = RoomStreamKey(actor.tenant_id, actor.org_id, work.room.id)
    start = datetime.now(UTC) + timedelta(seconds=1)
    direct_end, agent_end = start + timedelta(seconds=3), start + timedelta(seconds=9)
    work.period.confirmed_sources = {"owner": direct_end.isoformat()}
    db.add(
        ResourceGrant(
            org_id=actor.org_id,
            tenant_id=actor.tenant_id,
            resource_type="agent",
            resource_id=work.agents[0].id,
            relation="consumer",
            principal_type="user",
            principal_id=actor.user_id,
            granted_at=start,
            expires_at=agent_end,
        )
    )
    await db.execute(update(AuthzOutbox).values(processed_at=start))
    await db.commit()
    baseline, members = await read_room_roster_guard(db, key, multiplayer=True, now=start)
    assert members[actor.user_id] == (work.period.id, "owner", actor.is_super_user)
    for other in (
        RoomStreamKey(key.tenant_id, key.org_id, uuid4()),
        RoomStreamKey(key.tenant_id, uuid4(), key.room_id),
        RoomStreamKey(uuid4(), key.org_id, key.room_id),
    ):
        _, other_members = await read_room_roster_guard(db, other, multiplayer=True, now=start)
        assert other_members == {}
    expired_member, members = await read_room_roster_guard(
        db, key, multiplayer=True, now=direct_end
    )
    assert actor.user_id not in members
    expired_agent = await room_roster_hint(db, key, multiplayer=True, now=agent_end)
    assert None not in (baseline, expired_member, expired_agent)
    assert len({baseline, expired_member, expired_agent}) == 3


async def test_dirty_directory_reprojects_once_per_viewer_and_only_resets_changed_public_authors(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(database, "async_session", TestSession)
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    work = await make_direct_work(db)
    actor, agent = work.actor, work.agents[0]
    key = RoomStreamKey(actor.tenant_id, actor.org_id, work.room.id)
    # The fake OpenFGA's permission tuples are already visible. Settle its local outbox.
    await db.execute(update(AuthzOutbox).values(processed_at=datetime.now(UTC)))
    agent.name = "/.moldy-offload/private"
    await db.commit()
    monkeypatch.setattr(audience_module, "current_authz", lambda: work.authz)
    scope = await projection.timeline_scope(db, actor, room_id=key.room_id, authz=work.authz)
    assert scope.directory.get("agent", agent.id) is None
    hint = await room_roster_hint(db, key, multiplayer=True)
    assert hint is not None
    recheck = AsyncMock(wraps=projection.timeline_scope)
    monkeypatch.setattr(projection, "timeline_scope", recheck)
    view = TimelineViewer(actor, scope, int(time.time()) + 120, hint)
    audience = RoomTimelineAudience(RoomStreamCapacity())
    tabs = [RoomStreamMember(uuid4(), actor.user_id) for _ in range(2)]
    with ExitStack() as stack:
        for tab in tabs:
            stack.enter_context(audience.register(tab, view))
        assert list((await audience.batch(key, tabs)).values()) == [None, None]
        recheck.assert_not_awaited()
        agent.name = "/.moldy-offload/hidden"
        await db.commit()
        assert list((await audience.batch(key, tabs)).values()) == [None, None]
        assert recheck.await_count == 1
        assert list((await audience.batch(key, tabs)).values()) == [None, None]
        assert recheck.await_count == 1
        agent.name = "Public assistant"
        await db.commit()
        assert list((await audience.batch(key, tabs)).values()) == [RESET, RESET]
        assert recheck.await_count == 2


async def test_can_view_without_can_post_remains_open_until_the_permission_changes(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(database, "async_session", TestSession)
    work = await make_direct_work(db)
    actor = work.actor
    key = RoomStreamKey(actor.tenant_id, actor.org_id, work.room.id)
    service = AuthzService(FakeAuthz(allow(("can_view", f"room:{key.room_id}"))), mode="enforce")
    monkeypatch.setattr(audience_module, "current_authz", lambda: service)
    scope = await projection.timeline_scope(db, actor, room_id=key.room_id, authz=service)
    assert not scope.writable
    audience = RoomTimelineAudience(RoomStreamCapacity())
    tab = RoomStreamMember(uuid4(), actor.user_id)
    hint = await room_roster_hint(db, key, multiplayer=True)
    with audience.register(tab, TimelineViewer(actor, scope, int(time.time()) + 120, hint)):
        assert await audience.for_frame(key, tab) is None
        service = work.authz
        assert await audience.for_frame(key, tab) == RESET


async def test_failed_coalesced_check_closes_each_waiter_and_allows_a_fresh_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audience = RoomTimelineAudience(RoomStreamCapacity())
    key = RoomStreamKey(uuid4(), uuid4(), uuid4())
    member = RoomStreamMember(uuid4(), uuid4())
    errors = AsyncMock(side_effect=RuntimeError("synthetic failure"))
    monkeypatch.setattr(audience, "batch", errors)
    assert await asyncio.gather(*(audience.for_frame(key, member) for _ in range(3))) == [
        UNAVAILABLE,
        UNAVAILABLE,
        UNAVAILABLE,
    ]
    errors.assert_awaited_once()
    monkeypatch.setattr(audience, "batch", AsyncMock(return_value={member.subscription_id: None}))
    assert await audience.for_frame(key, member) is None


async def test_cancelling_a_check_before_its_first_turn_wakes_the_recipient() -> None:
    audience = RoomTimelineAudience(RoomStreamCapacity())
    key = RoomStreamKey(uuid4(), uuid4(), uuid4())
    member = RoomStreamMember(uuid4(), uuid4())
    request = asyncio.create_task(audience.for_frame(key, member))
    await asyncio.sleep(0)
    (check,) = audience._checks  # noqa: SLF001 -- cancel the scheduled, not-yet-started batch
    check.cancel()
    assert await asyncio.wait_for(request, 1) == UNAVAILABLE


async def test_skewed_frames_join_before_read_and_late_arrivals_require_a_new_decision(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    audience = RoomTimelineAudience(RoomStreamCapacity())
    key = RoomStreamKey(uuid4(), uuid4(), uuid4())
    first, second, late = (RoomStreamMember(uuid4(), uuid4()) for _ in range(3))
    entered, release = asyncio.Event(), asyncio.Event()
    reads: list[tuple[RoomStreamMember, ...]] = []

    async def permission(
        _key: RoomStreamKey, members: tuple[RoomStreamMember, ...], *, transmitting: bool
    ):
        assert transmitting
        reads.append(members)
        if len(reads) == 1:
            entered.set()
            await release.wait()
            return {m.subscription_id: None for m in members}
        assert release.is_set()
        return {m.subscription_id: audience_module.DENIED for m in members}

    monkeypatch.setattr(audience_module, "_FRAME_BATCH_SECONDS", 0.03)
    monkeypatch.setattr(audience, "batch", permission)
    early = asyncio.create_task(audience.for_frame(key, first))
    await asyncio.sleep(0.002)
    skewed = asyncio.create_task(audience.for_frame(key, second))
    await asyncio.wait_for(entered.wait(), 1)
    delayed = asyncio.create_task(audience.for_frame(key, late))
    await asyncio.sleep(0)
    release.set()
    assert await asyncio.gather(early, skewed, delayed) == [None, None, audience_module.DENIED]
    assert reads == [(first, second), (late,)]
