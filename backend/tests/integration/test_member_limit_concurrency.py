"""A competing policy edit cannot split a pair of limits or round its USD value."""

import asyncio
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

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
