"""H-06 ``usage.limit_warning`` at 80% and 100% (plan 8.7 "알림과 차단", 14.2)."""

from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.models.notification import Notification
from app.tenancy import limit_alerts, limits
from app.tenancy.limit_usage import LimitState, period_of
from app.tenancy.limits import admit_run
from tests.authz.e01_support import OTHER_ORG_ID, add_agent
from tests.authz.e09_support import acting_as
from tests.authz.h03_support import (
    OTHER,
    TEST_ORG_ID,
    TEST_TENANT_ID,
    TEST_USER_ID,
    grant_company_role,
    grant_org_role,
    seed_world,
)
from tests.authz.h06_support import (
    attribution,
    fresh_limits,
    set_agent_limit,
    set_member_limit,
    set_tenant_limits,
    spend,
)
from tests.conftest import TestSession

__all__ = ["fresh_limits"]
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("fresh_limits")]


@pytest.fixture
async def agent(db: AsyncSession) -> UUID:
    await seed_world(db)
    return (await add_agent(db)).id


async def _warnings() -> list[tuple[UUID, UUID | None, dict[str, object]]]:
    async with TestSession() as db:
        rows = await db.scalars(
            select(Notification)
            .where(Notification.kind == "usage.limit_warning")
            .order_by(Notification.created_at)
        )
        return [(row.user_id, row.org_id, dict(row.payload)) for row in rows]


async def _admit(db: AsyncSession, agent: UUID) -> None:
    try:
        await admit_run(db, attribution(agent), enforce=True)
    except AppError as error:
        assert error.code == "quota_exceeded"
    await db.rollback()


async def test_company_limit_warns_company_admins_once_per_threshold(
    db: AsyncSession, agent: UUID
) -> None:
    await grant_company_role(db, OTHER.id, "admin")
    await set_tenant_limits(db, monthly_spend_limit="10")
    await spend(db, "7.9", agent_id=agent)
    await _admit(db, agent)
    assert await _warnings() == []

    await spend(db, "0.1", agent_id=agent)  # 8 of 10 = 80%
    await _admit(db, agent)
    await _admit(db, agent)
    limit_alerts.reset_sent()  # another process: the stored row still dedupes
    limits.reset_cache()
    await _admit(db, agent)
    warnings = await _warnings()
    assert [(user, org, payload["threshold"]) for user, org, payload in warnings] == [
        (OTHER.id, None, 80)
    ]
    assert warnings[0][2]["scope"] == "tenant" and warnings[0][2]["limit"] == "10"

    await spend(db, "2", agent_id=agent)  # 100%: blocked and warned
    await _admit(db, agent)
    assert [payload["threshold"] for _, _, payload in await _warnings()] == [80, 100]


async def test_user_limit_warns_the_user_and_org_admins_agent_limit_only_admins(
    db: AsyncSession, agent: UUID
) -> None:
    await grant_org_role(db, OTHER.id, "admin")
    await set_member_limit(db, TEST_USER_ID, "10")
    await set_agent_limit(db, agent, "20")
    await spend(db, "16", agent_id=agent)  # user 160% (straight to 100), agent 80%
    await _admit(db, agent)
    found = {
        (payload["scope"], payload["threshold"], user, org)
        for user, org, payload in await _warnings()
    }
    assert found == {
        ("user", 100, TEST_USER_ID, TEST_ORG_ID),
        ("user", 100, OTHER.id, TEST_ORG_ID),
        ("agent", 80, OTHER.id, TEST_ORG_ID),
    }


async def test_warning_is_listed_with_its_target_in_the_bell(
    client: AsyncClient, test_app: FastAPI, db: AsyncSession, agent: UUID
) -> None:
    await set_member_limit(db, OTHER.id, "1")
    await spend(db, "1", user_id=OTHER.id)
    try:
        await admit_run(db, attribution(agent, user_id=OTHER.id), enforce=True)
    except AppError:
        await db.rollback()
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        page = (await client.get("/api/notifications")).json()
    item = page["items"][0]
    assert item["kind"] == "usage.limit_warning" and item["link"] == "/settings/usage"
    assert item["target"]["type"] == "usage_limit" and item["target"]["accessible"] is True
    assert item["payload"]["scope"] == "user" and item["payload"]["threshold"] == 100


async def test_member_alerts_keep_legacy_month_in_its_org_and_dedupe_per_recipient(
    db: AsyncSession, agent: UUID
) -> None:
    now = datetime.now(UTC)
    subject = limits.Subject(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    month = LimitState("user", TEST_USER_ID, Decimal(10), Decimal(10), period_of({}, now))
    week = replace(month, period=period_of({}, now, kind="week"))
    await grant_org_role(db, OTHER.id, "admin")
    # Only the member already saw the old monthly notification in the first organization.
    row = Notification(
        user_id=TEST_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        kind=limit_alerts.KIND,
        target_type="usage_limit",
        target_id=limit_alerts.alert_target(month, 100),
        payload={"threshold": 100},
    )
    db.add(row)
    await db.commit()
    for org in (TEST_ORG_ID, OTHER_ORG_ID):
        scope = replace(subject, org_id=org)
        await limit_alerts.send_alerts([week, month], scope)
        limit_alerts.reset_sent()
        # A 100% crossing satisfies the lower threshold even after process restart.
        await limit_alerts.send_alerts(
            [replace(week, used=Decimal(8)), replace(month, used=Decimal(8))], scope
        )
        await limit_alerts.send_alerts([replace(week, limit=Decimal(0))], scope)
    rows = (
        await db.scalars(select(Notification).where(Notification.kind == limit_alerts.KIND))
    ).all()
    assert len(rows) == 6
    assert {
        (row.org_id, row.user_id, row.payload.get("period_kind"), row.payload["threshold"])
        for row in rows
    } == {
        (TEST_ORG_ID, TEST_USER_ID, None, 100),
        (TEST_ORG_ID, TEST_USER_ID, "week", 100),
        (TEST_ORG_ID, OTHER.id, "week", 100),
        (TEST_ORG_ID, OTHER.id, "month", 100),
        (OTHER_ORG_ID, TEST_USER_ID, "week", 100),
        (OTHER_ORG_ID, TEST_USER_ID, "month", 100),
    }


async def test_member_thresholds_restart_each_week(db: AsyncSession, agent: UUID) -> None:
    from datetime import timedelta

    now = datetime(2026, 12, 4, tzinfo=UTC)
    subject = limits.Subject(TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    for moment in [now, now + timedelta(days=7)]:
        week = period_of({}, moment, kind="week")
        for used in [8, 8, 10, 10]:
            await limit_alerts.send_alerts(
                [LimitState("user", TEST_USER_ID, Decimal(10), Decimal(used), week)],
                subject,
            )
    rows = (
        await db.scalars(
            select(Notification).where(
                Notification.user_id == TEST_USER_ID, Notification.kind == limit_alerts.KIND
            )
        )
    ).all()
    assert sorted(row.payload["threshold"] for row in rows) == [80, 80, 100, 100]
    assert len({row.target_id for row in rows}) == 4
