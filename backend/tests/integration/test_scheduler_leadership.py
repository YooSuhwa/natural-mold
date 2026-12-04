"""Real PostgreSQL proof for scheduler advisory-lock handoff."""

from __future__ import annotations

import os

import pytest
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.mark.parametrize("failed_check", [False, True], ids=["release", "discard"])
@pytest.mark.asyncio
async def test_scheduler_leadership_is_exclusive_and_released_for_takeover(
    monkeypatch: pytest.MonkeyPatch,
    failed_check: bool,
) -> None:
    # Given two backend engines connected to one disposable PostgreSQL database.
    raw_url = os.environ.get("INTEGRATION_DATABASE_URL")
    if raw_url is None:
        pytest.skip("INTEGRATION_DATABASE_URL is required")
    parsed_url = make_url(raw_url)
    if not (parsed_url.database or "").startswith("moldy_pg_lane_"):
        pytest.fail("scheduler leadership requires a disposable PostgreSQL lane")
    async_url = parsed_url.set(drivername="postgresql+asyncpg")
    leader_engine = create_async_engine(async_url)
    contender_engine = create_async_engine(async_url)

    import app.scheduler as scheduler

    monkeypatch.setattr(scheduler, "engine", leader_engine)
    monkeypatch.setattr(scheduler, "_scheduler_leader_connection", None)

    try:
        # When the first backend acquires leadership.
        assert await scheduler.try_acquire_scheduler_leader() is True
        assert await scheduler.scheduler_leader_is_healthy() is True

        async with contender_engine.connect() as contender:
            blocked = bool(
                (
                    await contender.execute(
                        text("select pg_try_advisory_lock(:lock_id)"),
                        {"lock_id": scheduler._SCHEDULER_ADVISORY_LOCK_ID},
                    )
                ).scalar()
            )
            await contender.commit()

            # Then the second backend is fenced until the first releases the lock.
            assert blocked is False
            if failed_check:
                # A statement error leaves a live backend holding its session lock.
                from sqlalchemy.exc import DBAPIError

                holder = scheduler._scheduler_leader_connection
                assert holder is not None
                with pytest.raises(DBAPIError):
                    await holder.execute(text("select 1/0"))
                assert not await scheduler.scheduler_leader_is_healthy()
            else:
                await scheduler.release_scheduler_leader()
            acquired_after_release = bool(
                (
                    await contender.execute(
                        text("select pg_try_advisory_lock(:lock_id)"),
                        {"lock_id": scheduler._SCHEDULER_ADVISORY_LOCK_ID},
                    )
                ).scalar()
            )
            assert acquired_after_release is True
            await contender.execute(
                text("select pg_advisory_unlock(:lock_id)"),
                {"lock_id": scheduler._SCHEDULER_ADVISORY_LOCK_ID},
            )
            await contender.commit()
    finally:
        await scheduler.release_scheduler_leader()
        await leader_engine.dispose()
        await contender_engine.dispose()


@pytest.mark.parametrize("end", ["release", "disconnect", "aborted"])
async def test_skill_worker_session_lock_does_not_own_a_long_transaction(
    monkeypatch: pytest.MonkeyPatch,
    end: str,
) -> None:
    """The advisory session remains exclusive while idle, and can always be handed off."""
    from uuid import uuid4

    from sqlalchemy.exc import DBAPIError

    from app.services import skill_evaluation_worker_leader as leader

    raw_url = os.environ.get("INTEGRATION_DATABASE_URL")
    if raw_url is None:
        pytest.skip("INTEGRATION_DATABASE_URL is required")
    parsed = make_url(raw_url)
    if not (parsed.database or "").startswith("moldy_pg_lane_"):
        pytest.fail("skill worker leadership requires a disposable PostgreSQL lane")
    url = parsed.set(drivername="postgresql+asyncpg")
    name = f"skill-leader-{uuid4()}"
    engine = create_async_engine(url, connect_args={"server_settings": {"application_name": name}})
    observer = create_async_engine(url)
    monkeypatch.setattr(leader, "engine", engine)
    monkeypatch.setattr(leader, "_leader_connection", None)
    lock_id = leader._SKILL_EVALUATION_WORKER_LOCK_ID
    try:
        assert await leader.try_acquire_skill_evaluation_worker_leader()
        async with observer.connect() as other:
            row = (
                await other.execute(
                    text("""
                SELECT a.pid, a.state, a.xact_start IS NULL
                FROM pg_stat_activity a JOIN pg_locks l ON a.pid=l.pid
                WHERE a.application_name=:name AND a.datname=current_database()
                  AND a.usename=current_user AND l.locktype='advisory' AND l.granted
                  AND l.classid::bigint=:class_id AND l.objid::bigint=:object_id AND l.objsubid=1
            """),
                    {"name": name, "class_id": lock_id >> 32, "object_id": lock_id & 0xFFFFFFFF},
                )
            ).one()
            pid, state, transaction_ended = row
            assert (state, transaction_ended) == ("idle", True)
            args = {"lock_id": lock_id}
            acquire = text("SELECT pg_try_advisory_lock(:lock_id)")
            assert not await other.scalar(acquire, args)
            await other.commit()

            if end == "disconnect":
                assert await other.scalar(
                    text("SELECT pg_terminate_backend(:pid, 5000)"), {"pid": pid}
                )
                assert await other.scalar(acquire, args)
                await other.scalar(text("SELECT pg_advisory_unlock(:lock_id)"), args)
            elif end == "aborted":
                holder = leader._leader_connection
                assert holder is not None
                with pytest.raises(DBAPIError):
                    await holder.execute(text("SELECT 1/0"))
            await leader.release_skill_evaluation_worker_leader()
            assert await other.scalar(acquire, args)
            await other.scalar(text("SELECT pg_advisory_unlock(:lock_id)"), args)
            await other.commit()
    finally:
        await leader.release_skill_evaluation_worker_leader()
        await observer.dispose()
        await engine.dispose()
