"""A shared API reader observes committed keys through an RLS application connection."""

import asyncio
import time
from contextlib import AsyncExitStack
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app import database
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.database import bind_identity, tenant_session
from app.feature_settings import PROJECTS_ROOMS, ROOM_PROFILE_PHOTOS, with_feature
from app.jobs import wake
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.models.user import User
from app.services import room_timeline_audience as audience_module
from app.services import room_timeline_projection as projection
from app.services.room_journal import snapshot_journal
from app.services.room_timeline_audience import DENIED, RoomTimelineAudience, TimelineViewer
from app.services.room_timeline_detail_guard import room_detail_hints
from app.services.room_timeline_roster_guard import room_roster_hint, roster_guard_snapshot
from app.services.room_timeline_stream import RoomEventRef, RoomStreamKey, RoomStreamMember
from app.services.room_timeline_stream_capacity import RoomStreamCapacity
from app.services.room_timeline_stream_db import (
    create_room_timeline_hub,
    journal_keys,
    journal_watermarks,
)
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.test_room_journal_transactions import RoomOwner, _post
from tests.integration.test_room_journal_transactions import owner as owner
from tests.rooms.room_execution_fixture import seed_room_execution, seed_room_task
from tests.rooms.timeline_work_fixture import admit_room_execution_text


async def test_two_signed_details_share_one_live_check_and_reject_only_the_changed_run(
    lab: RlsLab,
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    actor = owner.context
    monkeypatch.setattr(database, "async_session", sessions)
    with lab.admin.begin() as setup:
        setup.execute(
            update(Tenant)
            .where(Tenant.id == actor.tenant_id)
            .values(settings=with_feature({}, PROJECTS_ROOMS, True))
        )
    async with tenant_session(actor, maker=sessions) as db:
        agent = (await db.scalars(select(Agent).where(Agent.org_id == actor.org_id))).one()
        agent.runtime_name = f"agent_{agent.id.hex[:8]}"
        await db.flush()
        first = await seed_room_execution(db, actor=actor, agent=agent)
        # The room-agent lane admits its next task only after the previous run completes.
        first.assignment.status = "completed"
        first.run.status = "completed"
        await db.flush()
        second = await seed_room_task(
            db, actor=actor, agent=agent, room=first.room, period=first.period, roster=first.roster
        )
        for rows in (first, second):
            await admit_room_execution_text(db, rows)
        await db.commit()
    key = RoomStreamKey(actor.tenant_id, actor.org_id, first.room.id)
    agent_ref, room_ref = f"agent:{agent.id}", f"room:{first.room.id}"
    permissions = {
        (f"user:{actor.user_id}", rel, room_ref) for rel in ("can_view", "can_post", "can_request")
    }
    can_run = (f"user:{actor.user_id}", "can_run", agent_ref)
    service = AuthzService(FakeAuthz(frozenset(permissions | {can_run})), mode="enforce")
    monkeypatch.setattr(audience_module, "current_authz", lambda: service)
    assignments = (first.assignment.id, second.assignment.id)
    audience = RoomTimelineAudience(RoomStreamCapacity())
    tabs = [RoomStreamMember(uuid4(), actor.user_id, a) for a in assignments]
    async with AsyncExitStack() as stack:
        async with tenant_session(actor, maker=sessions) as db:
            await roster_guard_snapshot(db)
            hint = await room_roster_hint(db, key, multiplayer=True)
            assert hint is not None
            details = await room_detail_hints(db, key, assignments)
            assert set(details) == set(assignments)
            for tab, assignment in zip(tabs, assignments, strict=True):
                scope = await projection.timeline_scope(
                    db, actor, room_id=key.room_id, assignment_id=assignment, authz=service
                )
                stack.enter_context(
                    audience.register(
                        tab,
                        TimelineViewer(
                            actor, scope, int(time.time()) + 120, hint, details[assignment]
                        ),
                    )
                )
        exact = AsyncMock(wraps=projection.timeline_scope)
        monkeypatch.setattr(projection, "timeline_scope", exact)
        assert list((await audience.batch(key, tabs)).values()) == [None, None]
        exact.assert_not_awaited()
        service = AuthzService(FakeAuthz(frozenset(permissions)), mode="enforce")
        assert list((await audience.batch(key, tabs)).values()) == [DENIED, DENIED]
        exact.assert_not_awaited()
        service = AuthzService(FakeAuthz(frozenset(permissions | {can_run})), mode="enforce")
        async with tenant_session(actor, maker=sessions) as db:
            await db.execute(
                update(ConversationRun)
                .where(ConversationRun.id == first.run.id)
                .values(runtime_policy_hash="c" * 64)
            )
            await db.commit()
        assert list((await audience.batch(key, tabs)).values()) == [DENIED, None]
        exact.assert_awaited_once()


async def test_rls_roster_hint_shares_the_opening_snapshot_and_detects_a_committed_rename(
    lab: RlsLab,
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    actor = owner.context
    key = RoomStreamKey(actor.tenant_id, actor.org_id, owner.room_id)
    async with tenant_session(actor, maker=sessions) as reader:
        await roster_guard_snapshot(reader)
        assert await reader.scalar(text("SHOW transaction_isolation")) == "repeatable read"
        before = await room_roster_hint(reader, key, multiplayer=True)
        assert before is not None
        async with sessions() as writer:
            await bind_identity(writer)
            await writer.execute(
                update(User)
                .where(User.id == actor.user_id)
                .values(display_name="Updated participant")
            )
            await writer.commit()
        assert before == await room_roster_hint(reader, key, multiplayer=True)
    async with tenant_session(actor, maker=sessions) as fresh:
        await roster_guard_snapshot(fresh)
        renamed = await room_roster_hint(fresh, key, multiplayer=True)
        assert renamed is not None and before != renamed
    with lab.admin.begin() as policy:
        current = policy.scalar(select(Tenant.settings).where(Tenant.id == actor.tenant_id))
        policy.execute(
            update(Tenant)
            .where(Tenant.id == actor.tenant_id)
            .values(settings=with_feature(current, ROOM_PROFILE_PHOTOS, False))
        )
    async with tenant_session(actor, maker=sessions) as fresh:
        await roster_guard_snapshot(fresh)
        assert renamed != await room_roster_hint(fresh, key, multiplayer=True)


async def test_shared_reader_receives_a_commit_before_snapshot_apply_and_after_listener_loss(
    lab: RlsLab,
    owner: RoomOwner,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    engine = sessions.kw["bind"]
    monkeypatch.setattr(database, "engine", engine)
    monkeypatch.setattr(database, "async_session", sessions)
    key = RoomStreamKey(owner.context.tenant_id, owner.context.org_id, owner.room_id)
    key_selects: list[str] = []

    def track(_conn: Any, _cursor: Any, sql: str, *_: Any) -> None:
        if sql.lstrip().startswith("SELECT room_events.seq, room_events.id"):
            key_selects.append(sql)

    async def allowed(
        _key: RoomStreamKey, members: tuple[RoomStreamMember, ...]
    ) -> dict[UUID, str | None]:
        return {m.subscription_id: None for m in members}

    event.listen(engine.sync_engine, "before_cursor_execute", track)
    hub = create_room_timeline_hub(allowed, capacity=RoomStreamCapacity())
    try:
        wake.start()
        async with asyncio.timeout(5):
            while not wake.listening():  # noqa: ASYNC110 -- wait for the PostgreSQL LISTEN echo.
                await asyncio.sleep(0.01)
        async with AsyncExitStack() as stack:
            tabs = [
                await stack.enter_async_context(hub.subscribe(key, user_id=owner.context.user_id))
                for _ in range(5)
            ]
            async with tenant_session(owner.context, maker=sessions) as db:
                async with snapshot_journal(db, owner.context, room_id=owner.room_id) as h:
                    assert h == 0
                await db.commit()
                first = await _post(db, owner, uuid4(), "Synthetic public post")
                await db.commit()
            for tab in tabs:
                tab.start_after(h)
            received = await asyncio.wait_for(
                asyncio.gather(*(t.next_candidates() for t in tabs)), 3
            )
            assert all(page == (RoomEventRef(1, first.event_id),) for page in received)
            assert len(key_selects) <= 2  # first page and a coalesced hint, regardless of tabs
            await wake.close()
            assert not wake.listening()
            async with tenant_session(owner.context, maker=sessions) as db:
                missing_wake = await _post(db, owner, uuid4(), "Committed without a listener")
                await db.commit()
            received = await asyncio.wait_for(
                asyncio.gather(*(t.next_candidates() for t in tabs)), 3
            )
            assert all(page == (RoomEventRef(2, missing_wake.event_id),) for page in received)
            assert hub.stats().watermark_batches_total > 0 and hub.stats().active_rooms == 1
            assert await journal_watermarks((key,)) == {key: 2}
            for wrong in (replace(key, tenant_id=lab.tenant_b), replace(key, org_id=uuid4())):
                assert not await journal_keys(wrong, 0, 20)
                assert not await journal_watermarks((wrong,))
    finally:
        await hub.close()
        await wake.close()
        event.remove(engine.sync_engine, "before_cursor_execute", track)
    assert (
        hub.stats().active_rooms == hub.stats().subscribers == hub.stats().active_db_sections == 0
    )
