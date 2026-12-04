"""PostgreSQL trigger capture, lossless delivery, and visibility of assignment status."""

import asyncio
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import UUID, uuid4

import pytest
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from sqlalchemy import delete, func, insert, inspect, select, text, update
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from alembic import command
from app import database, scheduler
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.config import settings
from app.database import platform_session, tenant_session
from app.models.notification import Notification
from app.models.organization import Tenant
from app.models.room import Room, RoomMemberPeriod
from app.models.room_assignment_status import RoomAssignmentStatusOutbox
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.scheduler_job_ids import LeaderSchedulerJobId
from app.scheduler_runtime import run_leader_scheduler_job
from app.services.platform.tenant_purge_rows import delete_company
from app.services.room_assignment_status_journal import project_room_statuses
from app.services.room_journal import snapshot_journal
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_grant_period_concurrency import commit_after_lock_wait

_POLICY = "a" * 64


def _actor(ids: dict[str, UUID]) -> OrgContext:
    return OrgContext(tenant_id=ids["tenants"], org_id=ids["organizations"], user_id=ids["users"])


def _anchor(db: Connection, ids: dict[str, UUID], audience: Literal["room", "requester"]) -> None:
    """Give the raw work fixture the successful v1 publication present on user-originated work."""
    room_id = ids["rooms"]
    scope = {"room_id": room_id, "tenant_id": ids["tenants"], "org_id": ids["organizations"]}
    receipt, message, user = uuid4(), ids["room_messages"], ids["users"]
    db.execute(
        insert(RoomCommandReceipt).values(
            **scope,
            id=receipt,
            actor_user_id=user,
            member_period_id=ids["room_member_periods"],
            operation="room_post",
            command_id=message,
            request_digest="f" * 64,
            digest_version="tenant-hmac-v1:0a0b0c0d",
            result={"messageId": str(message), "messageVersion": 1},
        )
    )
    db.execute(
        insert(RoomMessageVersion).values(
            **scope,
            message_id=message,
            version=1,
            state="posted",
            receipt_id=receipt,
            body="Synthetic task",
            body_digest="e" * 64,
            policy_version=_POLICY,
            detector_version="fixture",
            target_agent_ids=[str(ids["agents"])],
        )
    )
    db.execute(
        update(RoomMessage)
        .where(RoomMessage.id == message)
        .values(
            current_version=1,
            body_digest="e" * 64,
            policy_version=_POLICY,
            detector_version="fixture",
        )
    )
    db.execute(
        update(RoomRequest).where(RoomRequest.id == ids["room_requests"]).values(input_version=1)
    )
    db.execute(
        update(RoomAssignment)
        .where(RoomAssignment.id == ids["room_assignments"])
        .values(input_message_id=message, input_version=1)
    )
    seq = db.scalar(
        update(Room)
        .where(Room.id == room_id)
        .values(journal_seq=Room.journal_seq + 1)
        .returning(Room.journal_seq)
    )
    db.execute(
        insert(RoomEvent).values(
            **scope,
            seq=seq,
            origin_kind="command",
            origin_id=receipt,
            ordinal=0,
            frame=0,
            kind="message.posted",
            object_version=1,
            audience=audience,
            recipient_user_id=user if audience == "requester" else None,
            request_id=ids["room_requests"],
            message_id=message,
            message_version=1,
            policy_version=_POLICY,
        )
    )


async def _history(
    db: AsyncSession, room_id: UUID, audience: Literal["room", "requester"] = "room"
) -> list[RoomEvent]:
    return list(
        await db.scalars(
            select(RoomEvent)
            .where(
                RoomEvent.room_id == room_id,
                RoomEvent.kind == "assignment.status",
                RoomEvent.audience == audience,
            )
            .order_by(RoomEvent.seq)
        )
    )


async def _pending(db: AsyncSession, room_id: UUID, *, all_origins: bool = False) -> int:
    query = (
        select(func.count())
        .select_from(RoomAssignmentStatusOutbox)
        .where(RoomAssignmentStatusOutbox.room_id == room_id)
    )
    if not all_origins:
        query = query.where(RoomAssignmentStatusOutbox.origin_kind == "assignment")
    count = await db.scalar(query)
    assert count is not None
    return count


async def test_source_commit_rollback_and_competing_projections(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as db:
        ids = insert_work_graph(db, lab.tenant_a)
        _anchor(db, ids, "room")
    actor, room_id, assignment_id = _actor(ids), ids["rooms"], ids["room_assignments"]
    async with (
        tenant_session(actor, maker=sessions) as writer,
        tenant_session(actor, maker=sessions) as reader,
    ):
        assert await _pending(writer, room_id) == 1
        # PG's row trigger sees both raw UPDATE and the regular ORM flush.
        await writer.execute(
            text("UPDATE room_assignments SET status='running', wait_reason=NULL WHERE id=:id"),
            {"id": assignment_id},
        )
        assert await _pending(writer, room_id) == 2
        assert await _pending(reader, room_id) == 1
        await writer.rollback()
        assert await _pending(writer, room_id) == 1
        assignment = await writer.get(RoomAssignment, assignment_id)
        assert assignment is not None
        assignment.wait_reason = "held"
        await writer.flush()
        assignment.status, assignment.wait_reason = "running", None
        await writer.flush()
        assignment.queue_priority += 1
        await writer.flush()
        assignment.status, assignment.is_current = "canceled", False
        await writer.commit()
        assert await _pending(reader, room_id) == 4
        # An interrupted projector commits neither its acknowledgement nor its journal rows.
        await project_room_statuses(writer, actor, room_id)
        assert len(await _history(writer, room_id)) == 3
        assert await _history(reader, room_id) == []
        await writer.rollback()
        assert await _pending(reader, room_id) == 4
        pending = await _pending(reader, room_id, all_origins=True)
        assert await project_room_statuses(writer, actor, room_id, limit=2) == 2
        waiter = await reader.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(waiter, int)
        second = asyncio.create_task(project_room_statuses(reader, actor, room_id))
        assert await commit_after_lock_wait(writer, waiter, second) == pending - 2
        await reader.commit()

    async with tenant_session(actor, maker=sessions) as checked:
        assert await project_room_statuses(checked, actor, room_id) == 0
        assert await _pending(checked, room_id) == 0
        history = await _history(checked, room_id)
        assert [(e.status, e.wait_reason, e.is_current) for e in history] == [
            ("waiting", None, True),
            ("running", None, True),
            ("canceled", None, False),
        ]
        assert all(
            e.request_id == ids["room_requests"]
            and e.assignment_id == assignment_id
            and e.origin_kind == "assignment"
            and e.origin_id == assignment_id
            and e.frame == 0
            and e.attempt_no == 1
            for e in history
        )
        assert [e.ordinal for e in history] == sorted({e.ordinal for e in history})
        details = await _history(checked, room_id, "requester")
        assert [(e.status, e.wait_reason) for e in details] == [
            ("waiting", "question"),
            ("waiting", "held"),
            ("running", None),
            ("canceled", None),
        ]
        assert all(e.recipient_user_id == actor.user_id for e in details)
        # The public stream uses odd versions. A private-only reason change cannot advance it.
        assert [e.object_version for e in history] == [1, 3, 5]
        assert [e.object_version for e in details] == [2, 4, 6, 8]
        async with snapshot_journal(checked, actor, room_id=room_id) as horizon:
            positions = list(
                await checked.scalars(
                    select(RoomEvent.seq)
                    .where(RoomEvent.room_id == room_id)
                    .order_by(RoomEvent.seq)
                )
            )
            assert positions == list(range(1, horizon + 1))
            assert all(event.seq <= horizon for event in history)


async def test_status_inherits_root_audience_and_ignores_unpublished_work(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as db:
        public = insert_work_graph(db, lab.tenant_a)
        private = insert_work_graph(db, lab.tenant_a, same_room=public)
        unpublished = insert_work_graph(db, lab.tenant_a, same_room=public)
        foreign = insert_work_graph(db, lab.tenant_b)
        _anchor(db, public, "room")
        _anchor(db, private, "requester")
        _anchor(db, foreign, "room")
    room_id, actor = public["rooms"], _actor(public)
    async with tenant_session(actor, maker=sessions) as owner:
        assert await _pending(owner, foreign["rooms"]) == 0
        await project_room_statuses(owner, actor, room_id)
        await owner.commit()
        entries = await _history(owner, room_id)
        assert [(e.assignment_id, e.recipient_user_id, e.wait_reason) for e in entries] == [
            (public["room_assignments"], None, None)
        ]
        personal = await _history(owner, room_id, "requester")
        assert {(e.assignment_id, e.recipient_user_id, e.wait_reason) for e in personal} == {
            (public["room_assignments"], public["users"], "question"),
            (private["room_assignments"], private["users"], "question"),
        }
        assert all(e.request_id != unpublished["room_requests"] for e in personal)
        assert not any(e.request_id == unpublished["room_requests"] for e in entries)
        assert await _pending(owner, room_id) == 0

    async with tenant_session(_actor(foreign), maker=sessions) as outsider:
        assert await _history(outsider, room_id) == []
        assert await _pending(outsider, foreign["rooms"]) == 1


async def test_terminal_source_can_commit_while_room_command_waits_for_assignment(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    with lab.admin.begin() as db:
        ids = insert_work_graph(db, lab.tenant_a)
        _anchor(db, ids, "room")
    actor, room_id = _actor(ids), ids["rooms"]
    async with (
        tenant_session(actor, maker=sessions) as worker,
        tenant_session(actor, maker=sessions) as command,
    ):
        source = await worker.get(RoomAssignment, ids["room_assignments"], with_for_update=True)
        assert source is not None
        assert (await lock_room_command(command, actor, room_id)).id == room_id
        waiter = await command.scalar(text("SELECT pg_backend_pid()"))
        assert isinstance(waiter, int)
        # Flushing the worker's frozen event under its late lock must not acquire a
        # lock on any row of the command's earlier prefix, including an implicit FK lock.
        source.status, source.wait_reason = "completed", None
        follower = asyncio.create_task(command.get(RoomAssignment, source.id, with_for_update=True))
        current = await commit_after_lock_wait(worker, waiter, follower)
        assert current is not None and current.status == "completed"
        await command.commit()
        pending = await _pending(command, room_id, all_origins=True)
        assert await project_room_statuses(command, actor, room_id) == pending
        assert [event.status for event in await _history(command, room_id)] == [
            "waiting",
            "completed",
        ]


async def test_i77_downgrade_preserves_committed_transitions_and_skips_legacy_backfill(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rls_lab(revision="i77_room_status_outbox") as database:
        config = alembic_config(database.admin_url)
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        monkeypatch.setattr(settings, "database_url", async_url(database.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(database.admin_url))
        with database.admin.begin() as connection:
            ids = insert_work_graph(connection, database.tenant_a)
            _anchor(connection, ids, "room")
        # Upgrade the original i77 membership before exercising the current projector.
        await asyncio.to_thread(command.upgrade, config, "head")
        with pytest.raises(RuntimeError, match="outstanding Room status"):
            await asyncio.to_thread(command.downgrade, config, "i76_room_results")
        actor, room_id = _actor(ids), ids["rooms"]
        engine = create_async_engine(async_url(database.app_url))
        try:
            maker = async_sessionmaker(engine)
            async with tenant_session(actor, maker=maker) as owner:
                expected = await _pending(owner, room_id, all_origins=True)
                assert expected > 0
                assert await project_room_statuses(owner, actor, room_id) == expected
                await owner.commit()
                journal_ids = list(await owner.scalars(select(RoomEvent.id)))
                assert len(journal_ids) > 1
            # Later releases publish a notification for the same transition. Verify their
            # independent retention guard before removing just this disposable fixture's notice.
            with pytest.raises(RuntimeError, match="Retained Room notices"):
                await asyncio.to_thread(command.downgrade, config, "i76_room_results")
            with database.admin.begin() as connection:
                removed = connection.execute(
                    delete(Notification)
                    .where(
                        Notification.tenant_id == ids["tenants"],
                        Notification.user_id == actor.user_id,
                        Notification.target_id.in_(journal_ids),
                        Notification.kind.in_(
                            ("room.completed", "room.failed", "room.connection", "room.question")
                        ),
                    )
                    .returning(Notification.id)
                ).all()
                assert removed
            await asyncio.to_thread(command.downgrade, config, "i76_room_results")
            with database.admin.connect() as connection:
                assert not inspect(connection).has_table(RoomAssignmentStatusOutbox.__tablename__)
                assert set(connection.scalars(select(RoomEvent.id))) == set(journal_ids)
            await asyncio.to_thread(command.upgrade, config, "i77_room_status_outbox")
            async with tenant_session(actor, maker=maker) as owner:
                assert await _pending(owner, room_id, all_origins=True) == 0
                assert set(await owner.scalars(select(RoomEvent.id))) == set(journal_ids)
        finally:
            await engine.dispose()


async def test_company_purge_removes_only_its_pending_source_snapshots(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    # This module shares an RLS lab; use distinct companies exclusively for the purge.
    from tests.authz.i06_rls_lab import _seed_companies  # noqa: PLC2701

    own_tenant, other_tenant = uuid4(), uuid4()
    _seed_companies(lab.admin, own_tenant, other_tenant)
    now = datetime.now(UTC)
    with lab.admin.begin() as connection:
        own = insert_work_graph(connection, own_tenant)
        other = insert_work_graph(connection, other_tenant)
        connection.execute(
            update(Tenant)
            .where(Tenant.id == own_tenant)
            .values(
                status="deletion_scheduled",
                deletion_due_at=now - timedelta(days=1),
            )
        )
    async with tenant_session(_actor(own), maker=sessions) as own_scope:
        assert await _pending(own_scope, own["rooms"], all_origins=True) > 0
        assert await _pending(own_scope, other["rooms"], all_origins=True) == 0
    async with platform_session("tenant_lifecycle.purge", maker=sessions) as platform:
        assert await delete_company(platform, own_tenant, now) is not None
    with lab.admin.connect() as connection:
        query = select(func.count()).select_from(RoomAssignmentStatusOutbox)
        assert (
            connection.scalar(query.where(RoomAssignmentStatusOutbox.tenant_id == own_tenant)) == 0
        )
        assert (
            connection.execute(
                query.where(RoomAssignmentStatusOutbox.tenant_id == other_tenant)
            ).scalar_one()
            > 0
        )


async def test_real_leader_handoff_projects_hot_room_without_processing_closed_period(
    lab: RlsLab,
    sessions: async_sessionmaker[AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    record_property: Callable[[str, object], None],
) -> None:
    with lab.admin.begin() as connection:
        cold = insert_work_graph(connection, lab.tenant_a)
        # The dispatcher orders room UUIDs. Make the contended lane precede the active lane.
        contended, hot = sorted(
            (insert_work_graph(connection, lab.tenant_a, same_actor=cold) for _ in range(2)),
            key=lambda graph: graph["rooms"],
        )
        for graph in (cold, contended, hot):
            _anchor(connection, graph, "room")
        connection.execute(
            update(RoomMemberPeriod)
            .where(RoomMemberPeriod.id == cold["room_member_periods"])
            .values(ended_at=RoomMemberPeriod.joined_at)
        )

    actor, room_id = _actor(hot), hot["rooms"]
    engine = create_async_engine(async_url(lab.app_url))
    store = AsyncIOScheduler()
    monkeypatch.setattr(scheduler, "engine", engine)
    monkeypatch.setattr(database, "async_session", sessions)
    monkeypatch.setattr(scheduler, "_scheduler_leader_connection", None)
    monkeypatch.setattr(scheduler, "_scheduler_leader_guard", None)
    monkeypatch.setattr(scheduler, "get_scheduler", lambda: store)
    job_id = LeaderSchedulerJobId.ROOM_STATUS_PROJECTION
    store.start(paused=True)
    try:
        scheduler.register_room_publication_jobs()
        store.remove_job(LeaderSchedulerJobId.ROOM_RESULT_PROJECTION)
        # A second replica's physical connection currently owns the advisory lock.
        async with engine.connect() as old_leader:
            lock = {"id": scheduler._SCHEDULER_ADVISORY_LOCK_ID}  # noqa: SLF001
            assert await old_leader.scalar(text("SELECT pg_try_advisory_lock(:id)"), lock)
            assert not await scheduler.try_acquire_scheduler_leader()
            await run_leader_scheduler_job(job_id)
            async with tenant_session(actor, maker=sessions) as reader:
                assert await _history(reader, room_id) == []
            assert await old_leader.scalar(text("SELECT pg_advisory_unlock(:id)"), lock)
        assert await scheduler.try_acquire_scheduler_leader()
        # Timestamp the committed worker transition, then let the registered 1-second
        # job (including its real leadership check) pick it up without an explicit wake.
        async with tenant_session(actor, maker=sessions) as writer:
            await writer.execute(
                update(RoomAssignment)
                .where(RoomAssignment.id == hot["room_assignments"])
                .values(status="completed", wait_reason=None)
            )
            await writer.commit()
        started = time.monotonic()
        async with asyncio.timeout(10):
            async with (
                tenant_session(actor, maker=sessions) as reader,
                tenant_session(actor, maker=sessions) as blocker,
            ):
                assert await blocker.get(Room, contended["rooms"], with_for_update=True)
                store.resume()
                while not any(e.status == "completed" for e in await _history(reader, room_id)):
                    await reader.rollback()
                    await asyncio.sleep(0.02)
                record_property("takeover_commit_to_observed_seconds", time.monotonic() - started)
                assert [e.status for e in await _history(reader, room_id)] == [
                    "waiting",
                    "completed",
                ]
                assert await _pending(reader, room_id, all_origins=True) == 0
                assert await _pending(reader, cold["rooms"], all_origins=True) > 0
                assert await _history(reader, cold["rooms"]) == []
                assert await _pending(reader, contended["rooms"]) == 1
                assert await _history(reader, contended["rooms"]) == []
                await blocker.rollback()
                while not await _history(reader, contended["rooms"]):
                    await reader.rollback()
                    await asyncio.sleep(0.02)
                assert await _pending(reader, contended["rooms"], all_origins=True) == 0
    finally:
        store.shutdown(wait=False)
        await scheduler.release_scheduler_leader()
        await engine.dispose()
