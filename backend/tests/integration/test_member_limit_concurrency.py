"""A competing policy edit cannot split a pair of limits or round its USD value."""

import asyncio
from contextlib import AsyncExitStack
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.authz.usage_limit_access import LimitTarget
from app.config import settings
from app.exceptions import AppError
from app.models.audit_event import AuditEvent
from app.schemas.usage_limits import UsageLimitUpdate
from app.services.tenants.versioning import etag
from app.tenancy.limit_settings import limit_view, version_of
from app.tenancy.limit_writes import LimitWrite, save_limits
from tests.authz.h03_support import ME, OTHER, TEST_ORG_ID, TEST_TENANT_ID
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.integration.test_room_grant_period_concurrency import commit_after_lock_wait


async def test_two_writers_share_one_org_etag(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "weekly_limit_writes_enabled", True)
    target = LimitTarget("user", ME.id, TEST_TENANT_ID, TEST_ORG_ID)
    precise = Decimal("123456789012.12345678")
    first = UsageLimitUpdate(weekly_spend_limit=precise, monthly_spend_limit=Decimal(50))
    second = UsageLimitUpdate(weekly_spend_limit=Decimal(0), monthly_spend_limit=Decimal(1))
    with rls_lab() as lab:
        engine = create_async_engine(async_url(lab.admin_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        try:
            async with sessions() as holder, sessions() as waiter:
                await ensure_unit_scope(holder, ME)
                await ensure_unit_scope(holder, OTHER)
                await holder.commit()
                version = etag(await version_of(holder, target))
                assert etag(await version_of(waiter, target)) == version
                await save_limits(LimitWrite(holder, ME, None, version), target, first)
                pid = await waiter.scalar(text("select pg_backend_pid()"))
                assert isinstance(pid, int)
                competing = asyncio.create_task(
                    save_limits(LimitWrite(waiter, OTHER, None, version), target, second)
                )
                with pytest.raises(AppError) as stale:
                    await commit_after_lock_wait(holder, pid, competing)
                assert (stale.value.status, stale.value.code) == (409, "stale_version")
            async with sessions() as reader:
                saved = await limit_view(reader, target)
                assert saved.weekly_spend_limit == precise
                assert saved.monthly_spend_limit == 50
                assert etag(await version_of(reader, target)) != version
                assert (
                    await reader.scalar(
                        select(func.count()).where(AuditEvent.action == "policy.limits_update")
                    )
                    == 1
                )
        finally:
            await engine.dispose()


async def test_two_warning_writers_send_one_per_threshold_and_period(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    from dataclasses import replace

    from app.models.notification import Notification
    from app.tenancy import limit_alerts
    from app.tenancy.limit_usage import LimitState, Subject, period_of

    subject = Subject(TEST_TENANT_ID, TEST_ORG_ID, ME.id)
    week = LimitState("user", ME.id, Decimal(10), Decimal(10), period_of({}, kind="week"))
    month = replace(week, period=period_of({}))
    with rls_lab() as lab:
        engine = create_async_engine(async_url(lab.admin_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(limit_alerts, "async_session", sessions)
        try:
            async with sessions() as db:
                await ensure_unit_scope(db, ME)
                await db.commit()
            writers = 4
            async with AsyncExitStack() as stack:
                prepared = [await stack.enter_async_context(sessions()) for _ in range(writers)]
                readers = await asyncio.gather(
                    *(limit_alerts.recipients(session, week, subject) for session in prepared)
                )
                assert all(ME.id in users for users in readers)
                pids = [
                    await session.scalar(text("select pg_backend_pid()")) for session in prepared
                ]
                assert None not in pids and len(set(pids)) == writers

            logger = limit_alerts.logger
            monkeypatch.setattr(logger, "handlers", [*logger.handlers, caplog.handler])

            async def check_delivery() -> None:
                warnings = [
                    record
                    for record in caplog.records
                    if record.name == logger.name and record.levelname == "WARNING"
                ]
                assert not any(
                    record.exc_info and isinstance(record.exc_info[1], TimeoutError)
                    for record in warnings
                )
                assert not warnings
                async with sessions() as db:
                    rows = list(await db.scalars(select(Notification).filter_by(user_id=ME.id)))
                    delivered = [(r.payload["period_kind"], r.payload["threshold"]) for r in rows]
                    assert len(set(delivered)) == len(delivered)
                    assert ("week", 100) in delivered
                    assert ("month", 100) in delivered
                    assert sorted(delivered) == [("month", 100), ("week", 100)]

            await asyncio.gather(
                *(limit_alerts.send_alerts([week, month], subject) for _ in range(writers))
            )
            await check_delivery()
            await limit_alerts.send_alerts([replace(week, used=Decimal(8))], subject)
            await check_delivery()
        finally:
            await engine.dispose()


async def test_a_warning_that_waits_too_long_is_sent_by_the_next_check(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from app.authz.notifications import lock_notification_key
    from app.models.notification import Notification
    from app.tenancy import limit_alerts
    from app.tenancy.limit_usage import LimitState, Subject, period_of

    subject = Subject(TEST_TENANT_ID, TEST_ORG_ID, ME.id)
    week = LimitState("user", ME.id, Decimal(10), Decimal(10), period_of({}, kind="week"))
    turn = (limit_alerts.KIND, ME.id, limit_alerts.alert_target(week, 100, subject))
    delivered = select(func.count()).select_from(Notification)
    logger = limit_alerts.logger
    monkeypatch.setattr(logger, "handlers", [*logger.handlers, caplog.handler])
    with rls_lab() as lab:
        engine = create_async_engine(async_url(lab.admin_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        monkeypatch.setattr(limit_alerts, "async_session", sessions)
        try:
            async with sessions() as other:
                await ensure_unit_scope(other, ME)
                await other.commit()
                await lock_notification_key(other, *turn)
                with monkeypatch.context() as patch:
                    patch.setattr(limit_alerts, "ALERT_TIMEOUT", 0.3)
                    async with asyncio.timeout(30):
                        await limit_alerts.send_alerts([week], subject)
                failures = {record.exc_info[0] for record in caplog.records if record.exc_info}
                assert failures == {TimeoutError}
                assert await other.scalar(delivered) == 0
                await other.rollback()

                await limit_alerts.send_alerts([week], subject)
                assert await other.scalar(delivered) == 1
        finally:
            await engine.dispose()


async def test_concurrent_reader_cannot_restore_the_precommit_budget(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from fastapi import Response
    from starlette.requests import Request

    from app.routers.usage_limits import put_usage_limit
    from app.tenancy import limits
    from app.tenancy.limit_usage import LimitState, Subject

    subject = Subject(TEST_TENANT_ID, TEST_ORG_ID, ME.id)
    target = LimitTarget("user", ME.id, TEST_TENANT_ID, TEST_ORG_ID)
    monkeypatch.setattr(settings, "weekly_limit_writes_enabled", True)
    read, release = asyncio.Event(), asyncio.Event()
    with rls_lab() as lab:
        engine = create_async_engine(async_url(lab.admin_url))
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        limits.reset_cache()
        try:
            async with sessions() as writer, sessions() as reader:
                await ensure_unit_scope(writer, ME)
                await writer.commit()

                async def set_week(value: int) -> None:
                    version = etag(await version_of(writer, target))
                    await put_usage_limit(
                        UsageLimitUpdate(weekly_spend_limit=Decimal(value)),
                        Request({"type": "http", "headers": []}),
                        Response(),
                        None,
                        target,
                        version,
                        ME,
                        writer,
                    )

                await set_week(20)
                original = limits.limit_states

                async def delayed(db: AsyncSession, who: Subject) -> tuple[LimitState, ...]:
                    result = await original(db, who)
                    read.set()
                    await release.wait()
                    return result

                monkeypatch.setattr(limits, "limit_states", delayed)
                pending = asyncio.create_task(limits.UsageLimits.states(reader, subject))
                try:
                    await asyncio.wait_for(read.wait(), 30)
                    await set_week(10)
                finally:
                    release.set()
                assert (await pending)[0].limit == 20
                assert (await limits.UsageLimits.states(reader, subject))[0].limit == 10
                version = etag(await version_of(writer, target))
                await save_limits(
                    LimitWrite(writer, ME, None, version),
                    target,
                    UsageLimitUpdate(weekly_spend_limit=Decimal(0)),
                )
                assert (await limit_view(reader, target)).weekly_spend_limit == 10
                await writer.rollback()
                assert (await limit_view(reader, target)).weekly_spend_limit == 10
                assert (await limits.UsageLimits.states(reader, subject))[0].limit == 10
        finally:
            limits.reset_cache()
            await engine.dispose()
