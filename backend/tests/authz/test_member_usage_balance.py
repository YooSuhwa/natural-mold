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


async def test_independent_period_policies_apply_to_already_posted_usage(db: AsyncSession) -> None:
    await seed_world(db)
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
    org = await db.get_one(Organization, TEST_ORG_ID)
    db.add(
        DailySpendUser(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            date=date(2026, 12, 4),
            total_cost_usd=Decimal("12.50"),
            request_count=25,
        )
    )
    moment = datetime(2026, 12, 4, tzinfo=UTC)
    for week, month, periods, remaining in [
        (20, None, ["week"], Decimal("7.5")),
        (None, 50, ["month"], Decimal("37.5")),
        (20, 50, ["week", "month"], Decimal("7.5")),
        (None, None, [], None),
    ]:
        member.weekly_spend_limit = Decimal(week) if week is not None else None
        member.monthly_spend_limit = Decimal(month) if month is not None else None
        await db.commit()
        view = await my_usage_limit(db, unit_context(TEST_USER_ID), now=moment)
        assert [p.period for p in view.periods] == periods
        assert view.available_amount == remaining
        assert view.month_totals.cost_usd == Decimal("12.50")
        assert (view.month_totals.starts_at, view.month_totals.resets_at) == (
            datetime(2026, 12, 1, tzinfo=UTC),
            datetime(2027, 1, 1, tzinfo=UTC),
        )
    org.monthly_spend_limit = Decimal("12.50")
    await db.commit()
    shared = await my_usage_limit(db, unit_context(TEST_USER_ID), now=moment)
    assert shared.periods == [] and shared.available_amount == 0
    assert shared.available_reason == "shared" and shared.blocking_reasons == ["shared"]


async def test_inheritance_subcent_and_month_turnover_keep_the_same_week(db: AsyncSession) -> None:
    await seed_world(db)
    org = await db.get_one(Organization, TEST_ORG_ID)
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, TEST_USER_ID))
    org.settings = {**org.settings, "default_member_weekly_limit": "15"}
    member.monthly_spend_limit = Decimal("50")
    db.add(
        DailySpendUser(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            date=date(2026, 12, 31),
            total_cost_usd=Decimal("12.50"),
            request_count=1,
        )
    )
    before = datetime.fromisoformat("2026-12-31T23:59:59+00:00")
    for own, amount, source in [
        (Decimal("20"), Decimal("7.50"), "member"),
        (None, Decimal("2.50"), "org_default"),
        (Decimal("12.50000001"), Decimal("0.00000001"), "member"),
        (Decimal("0"), Decimal("0"), "member"),
    ]:
        member.weekly_spend_limit = own
        await db.commit()
        view = await my_usage_limit(db, unit_context(TEST_USER_ID), now=before)
        assert view.available_amount == amount and view.periods[0].source == source
        assert view.is_blocked == (amount == 0)
    member.weekly_spend_limit = None
    db.add(
        DailySpendUser(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            date=date(2027, 1, 1),
            total_cost_usd=Decimal("1"),
            request_count=1,
        )
    )
    await db.commit()
    after = await my_usage_limit(
        db, unit_context(TEST_USER_ID), now=datetime(2027, 1, 1, tzinfo=UTC)
    )
    assert [(p.period, p.used) for p in after.periods] == [("week", Decimal("13.50")), ("month", 1)]
    assert after.month_totals.cost_usd == 1
