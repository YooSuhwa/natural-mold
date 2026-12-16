"""Boundary tests use actual daily postings rather than synthetic limit states."""

from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.models.notification import Notification
from app.models.organization import Organization, OrganizationMember
from app.services.spend_flush import write_daily_spend
from app.services.spend_writer import SpendEntry
from app.services.tenant_usage import my_usage_limit
from app.tenancy import limits
from app.tenancy.limit_usage import period_of, spend_used
from tests.authz.e01_support import add_agent
from tests.authz.h03_support import TEST_ORG_ID, TEST_TENANT_ID, TEST_USER_ID, seed_world
from tests.authz.h06_support import (
    attribution,
    fresh_limits,
    set_agent_limit,
    set_member_limit,
    set_org_limit,
    set_tenant_limits,
)
from tests.authz.unit_scope_fixture import unit_context

__all__ = ["fresh_limits"]
pytestmark = pytest.mark.usefixtures("fresh_limits")


def posting(day: date, amount: str, agent_id: UUID | None = None) -> SpendEntry:
    return SpendEntry(
        day,
        TEST_USER_ID,
        3,
        2,
        Decimal(amount),
        agent_id=agent_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )


@pytest.mark.parametrize(
    ("local_day", "prior_month", "prior_week"),
    [
        ("2026-06-01", "2026-05-01", "2026-05-25"),
        ("2027-01-01", "2026-12-01", "2026-12-28"),
        ("2026-12-14", "2026-12-01", "2026-12-07"),
    ],
)
async def test_seoul_reset(
    db: AsyncSession, local_day: str, prior_month: str, prior_week: str
) -> None:
    from datetime import timedelta

    await seed_world(db)
    day = date.fromisoformat(local_day)
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
    member.weekly_spend_limit = member.monthly_spend_limit = Decimal(10)
    await write_daily_spend(db, [posting(day - timedelta(days=1), "10"), posting(day, "2")])
    await db.commit()
    for clock in ("00:00:00", "08:59:59", "09:00:00"):
        now = datetime.fromisoformat(f"{local_day}T{clock}").replace(tzinfo=ZoneInfo("Asia/Seoul"))
        view = await my_usage_limit(db, unit_context(TEST_USER_ID), now=now)
        for state in view.periods:
            prior = prior_week if state.period == "week" else prior_month
            boundary = day.weekday() == 0 if state.period == "week" else day.day == 1
            after = boundary and clock == "09:00:00"
            assert state.starts_at.date() == (day if after else date.fromisoformat(prior))
            assert state.used == (2 if after else 10 if boundary else 12)
            assert state.resets_at.astimezone(now.tzinfo).hour == 9
            assert state.starts_at <= now < state.resets_at
            if boundary and not after:
                assert state.resets_at.date() == day


@pytest.mark.parametrize(
    ("before", "reset", "next_reset"),
    [
        ("2026-03-09T23:59:59Z", "2026-03-10T00:00:00Z", "2026-03-17T00:00:00Z"),
        ("2026-11-02T23:59:59Z", "2026-11-03T00:00:00Z", "2026-11-10T00:00:00Z"),
    ],
)
async def test_dst_week(db: AsyncSession, before: str, reset: str, next_reset: str) -> None:
    await seed_world(db)
    settings = {"timezone": "America/New_York"}
    old = period_of(settings, datetime.fromisoformat(before), kind="week")
    new = period_of(settings, datetime.fromisoformat(reset), kind="week")
    assert old.resets_at == new.starts_at == datetime.fromisoformat(reset)
    assert new.resets_at == datetime.fromisoformat(next_reset)
    await write_daily_spend(
        db, [posting(datetime.fromisoformat(before).date(), "8"), posting(new.start, "2")]
    )
    assert await spend_used(db, "tenant", TEST_TENANT_ID, old) == 8
    assert await spend_used(db, "tenant", TEST_TENANT_ID, new) == 2


@pytest.mark.parametrize("scope", ["tenant", "org", "user", "agent", "default"])
async def test_exact_thresholds(db: AsyncSession, scope: str) -> None:
    await seed_world(db)
    agent = await add_agent(db)
    subject = limits.subject_of(attribution(agent.id))
    await limits.UsageLimits.check(db, subject)
    assert not await limits.UsageLimits.states(db, subject)
    if scope == "tenant":
        await set_tenant_limits(db, monthly_spend_limit="10")
    elif scope == "org":
        await set_org_limit(db, "10")
    elif scope == "agent":
        await set_agent_limit(db, agent.id, "10")
    else:
        org = await db.get_one(Organization, TEST_ORG_ID)
        org.settings = {**org.settings, "default_member_limit": "10" if scope == "default" else "5"}
        await set_member_limit(db, TEST_USER_ID, "10" if scope == "user" else None)
    day = datetime.now(UTC).date()
    for delta, total in [
        ("7.99999999", "7.99999999"),
        ("0.00000001", "8"),
        ("1.99999999", "9.99999999"),
        ("0.00000001", "10"),
        ("0.25", "10.25"),
    ]:
        await write_daily_spend(db, [posting(day, delta, agent.id)])
        await db.commit()
        if total == "8":
            assert (await limits.UsageLimits.states(db, subject))[0].used == Decimal("7.99999999")
            limits.reset_cache()
        [state] = await limits.UsageLimits.states(db, subject)
        assert state.used == Decimal(total)
        if scope == "default":
            assert state.source == "org_default"
        for _ in range(2):
            if state.used < 10:
                await limits.UsageLimits.check(db, subject)
            else:
                with pytest.raises(AppError) as caught:
                    await limits.UsageLimits.check(db, subject)
                assert (caught.value.status, caught.value.code) == (429, "quota_exceeded")
                details = caught.value.details or {}
                assert details["scope"] == ("user" if scope == "default" else scope)
                assert details["resets_at"] == state.period.resets_at
                assert ("used" in details) == ("limit" in details) == (scope in ("default", "user"))
        if scope in ("default", "user"):
            warnings = list(
                await db.scalars(
                    select(Notification).filter_by(user_id=TEST_USER_ID, kind="usage.limit_warning")
                )
            )
            assert sorted(w.payload["threshold"] for w in warnings) == [
                v for v in (80, 100) if state.used * 10 >= v
            ]


@pytest.mark.parametrize("default", [True, False])
async def test_weekly_enforcement_survives_write_freeze(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, default: bool
) -> None:
    from types import SimpleNamespace

    from app.config import settings

    await seed_world(db)
    subject = limits.subject_of(attribution((await add_agent(db)).id))
    if default:
        org = await db.get_one(Organization, TEST_ORG_ID)
        org.settings = {**org.settings, "default_member_weekly_limit": "10"}
    else:
        member = await db.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
        member.weekly_spend_limit = Decimal(10)
    monkeypatch.setattr(settings, "weekly_limit_writes_enabled", False)
    tick = 0.0
    monkeypatch.setattr(limits, "time", SimpleNamespace(monotonic=lambda: tick))
    day = datetime.now(UTC).date()

    async def add(amount: str) -> None:
        await write_daily_spend(db, [posting(day, amount)])
        await db.commit()

    await add("7.99999999")
    [initial] = await limits.UsageLimits.states(db, subject)
    assert initial.source == ("org_default" if default else "member")
    assert initial.used == Decimal("7.99999999")
    await add("0.00000001")
    tick = 9.999
    assert await limits.UsageLimits.states(db, subject) == (initial,)
    tick = 10.0
    assert (await limits.UsageLimits.states(db, subject))[0].used == 8
    await add("2")
    with pytest.raises(AppError) as denied:
        await limits.UsageLimits.check(db, subject)
    assert denied.value.status == 429
    assert (denied.value.details or {})["kind"] == "weekly_spend"
