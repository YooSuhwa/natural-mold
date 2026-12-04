"""Personal balance, scope privacy and the independent billing-month totals."""

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.daily_spend_user import DailySpendUser
from app.models.organization import Organization, OrganizationMember
from app.schemas.usage_limits import MyUsageLimit
from app.services.tenant_usage import my_usage_limit
from tests.authz.d04_support import OTHER_ORG_ID
from tests.authz.h03_support import OTHER, TEST_ORG_ID, TEST_TENANT_ID, TEST_USER_ID, seed_world
from tests.authz.unit_scope_fixture import unit_context

CONTRACT_FIXTURE = (
    Path(__file__).resolve().parents[3] / "frontend/tests/fixtures/member-usage-limits.json"
)


async def test_settled_member_budget_and_month_totals(db: AsyncSession) -> None:
    await seed_world(db)
    moment = datetime(2026, 12, 4, tzinfo=UTC)
    month_start = datetime(2026, 12, 1, tzinfo=UTC)
    month_end = datetime(2027, 1, 1, tzinfo=UTC)
    ctx = unit_context(TEST_USER_ID)
    empty = await my_usage_limit(db, ctx, now=moment)
    assert empty.periods == [] and empty.available_amount is None
    assert empty.month_totals.starts_at == month_start and empty.month_totals.resets_at == month_end
    assert empty.month_totals.request_count == 0
    for org_id, user_id, day, cost in [
        (TEST_ORG_ID, TEST_USER_ID, date(2026, 12, 2), "12.50"),
        (TEST_ORG_ID, TEST_USER_ID, date(2026, 11, 30), "1"),
        (OTHER_ORG_ID, TEST_USER_ID, date(2026, 12, 2), "9"),
        (TEST_ORG_ID, OTHER.id, date(2026, 12, 2), "2.50"),
    ]:
        db.add(
            DailySpendUser(
                org_id=org_id,
                tenant_id=TEST_TENANT_ID,
                user_id=user_id,
                date=day,
                total_cost_usd=Decimal(cost),
                total_tokens_in=600000,
                total_tokens_out=25000,
                request_count=25,
            )
        )
    org = await db.get_one(Organization, TEST_ORG_ID)
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
    org.settings = {**org.settings, "default_member_weekly_limit": "20"}
    member.monthly_spend_limit = Decimal(50)
    org.monthly_spend_limit = Decimal(20)
    await db.commit()
    summary = await my_usage_limit(db, ctx, now=moment)
    assert summary.available_reason == "shared" and summary.available_amount == 5
    assert [(p.source, p.period, p.used, p.remaining) for p in summary.periods] == [
        ("org_default", "week", Decimal("13.5"), Decimal("6.5")),
        ("member", "month", Decimal("12.5"), Decimal("37.5")),
    ]
    assert summary.month_totals.cost_usd == Decimal("12.5")
    assert (summary.month_totals.total_tokens, summary.month_totals.request_count) == (625000, 25)
    member.weekly_spend_limit = Decimal("13.5")
    member.monthly_spend_limit = None
    await db.commit()
    week = await my_usage_limit(db, ctx, now=moment)
    assert not week.blocked and week.is_blocked and week.blocking_reasons == ["week"]
    assert week.month_totals == summary.month_totals
    org.monthly_spend_limit = Decimal(15)
    await db.commit()
    both = await my_usage_limit(db, ctx, now=moment)
    assert both.blocking_reasons == ["shared", "week"]
    assert both.recovery == "reset" and both.retry_at == month_end
    member.weekly_spend_limit = Decimal(0)
    await db.commit()
    zero = await my_usage_limit(db, ctx, now=moment)
    assert zero.retry_at is None and zero.recovery == "policy_change"


async def test_frontend_contract_fixture(db: AsyncSession) -> None:
    await seed_world(db)
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
    member.weekly_spend_limit = Decimal(20)
    member.monthly_spend_limit = Decimal(50)
    db.add(
        DailySpendUser(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            date=date(2026, 12, 2),
            total_cost_usd=Decimal("12.50"),
            total_tokens_in=600000,
            total_tokens_out=25000,
            request_count=25,
        )
    )
    await db.commit()
    actual = await my_usage_limit(
        db, unit_context(TEST_USER_ID), now=datetime(2026, 12, 4, tzinfo=UTC)
    )
    assert actual == MyUsageLimit.model_validate_json(CONTRACT_FIXTURE.read_text())
