"""The existing SELF views are personal across organizations in the active company."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import pytest
from sqlalchemy import update

from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.models.agent import Agent
from app.models.daily_spend_user import DailySpendUser
from app.models.organization import Organization, OrganizationMember, Tenant
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from tests.conftest import make_model

pytest_plugins = ["tests.authz.private_scope_fixture"]
pytestmark = pytest.mark.asyncio


@pytest.fixture
async def billed(db, private_scopes):
    a, b = private_scopes.first, private_scopes.second
    extra = Organization(tenant_id=a.tenant_id, name="A2", slug="a2")
    db.add(extra)
    await db.flush()
    db.add(OrganizationMember(tenant_id=a.tenant_id, org_id=extra.id, user_id=a.user_id))
    now = datetime.now(UTC).replace(tzinfo=None)
    model = await make_model(db)
    for tenant, org, name, count in (
        (a.tenant_id, a.org_id, "A", 3),
        (a.tenant_id, extra.id, "A2", 7),
        (b.tenant_id, b.org_id, "B", 100),
    ):
        scope = {"tenant_id": tenant, "org_id": org}
        agent = Agent(
            **scope, user_id=a.user_id, name=name, model_id=model.id, system_prompt="test"
        )
        db.add(agent)
        await db.flush()
        db.add(
            DailySpendUser(
                **scope,
                user_id=a.user_id,
                date=now.date(),
                total_tokens_in=count,
                total_cost_usd=Decimal(count) / 100,
                request_count=2,
            )
        )
        for tokens in (1, count - 1):
            usage = TokenUsage(
                **scope,
                agent_id=agent.id,
                caller_user_id=a.user_id,
                model_name="test",
                conversation_id=uuid4(),
                created_at=now,
                prompt_tokens=tokens,
                completion_tokens=0,
                total_tokens=tokens,
                estimated_cost=Decimal(tokens) / 100,
            )
            db.add(usage)
            await db.flush()
            if tokens != 1:
                db.add(
                    SpendEvent(
                        **scope,
                        event_id=uuid4(),
                        usage_id=usage.id,
                        agent_id=agent.id,
                        model_id=model.id,
                        user_id=a.user_id,
                        tokens_in=tokens,
                        tokens_out=0,
                        request_count=1,
                        cost_usd=Decimal(tokens) / 100,
                        settled_at=now,
                        spent_on=now.date(),
                    )
                )
    await db.commit()
    return a, b


async def test_period_totals_and_agent_rows_follow_company_switch(raw_client, billed):
    a, b = billed
    for ctx, amounts in [(a, {"A": 3, "A2": 7}), (b, {"B": 100}), (a, {"A": 3, "A2": 7})]:
        raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(ctx.org_id))
        for query in ("?period=7d", "?period=all", ""):
            response = await raw_client.get("/api/usage/summary" + query)
            assert response.status_code == 200, response.text
            data = response.json()
            assert data["total_tokens"] == sum(amounts.values())
            assert data["estimated_cost_usd"] == sum(amounts.values()) / 100
            assert {r["agent_name"]: r["total_tokens"] for r in data["by_agent"]} == amounts
            assert {r["agent_name"]: r["estimated_cost"] for r in data["by_agent"]} == {
                k: v / 100 for k, v in amounts.items()
            }


@pytest.mark.parametrize("axis", ["user", "agent", "model"])
async def test_daily_and_personal_scopes_are_distinct(raw_client, billed, axis):
    a, b = billed
    for ctx, company, personal in ((a, 10, 3), (b, 100, 100)):
        raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(ctx.org_id))
        for path, expected in (("/api/usage/daily", company), ("/api/me/usage/daily", personal)):
            response = await raw_client.get(
                path, params={"target_kind": axis, "group_by": "target"}
            )
            assert response.status_code == 200, response.text
            assert sum(row["total_tokens_in"] for row in response.json()) == expected


async def test_unavailable_company_does_not_combine_ledger_rows(raw_client, billed, org_fixture):
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(org_fixture.foreign))
    for path in ("/api/usage/summary", "/api/usage/daily?target_kind=user"):
        response = await raw_client.get(path)
        assert response.status_code == 403


async def test_unassigned_costs_only_count_with_known_company(raw_client, db, billed):
    a, b = billed
    today = datetime.now(UTC).date()
    for tenant, count in ((a.tenant_id, 8), (b.tenant_id, 75), (None, 800)):
        db.add(
            DailySpendUser(
                tenant_id=tenant,
                org_id=None,
                user_id=a.user_id,
                date=today,
                total_tokens_in=count,
                total_cost_usd=Decimal(count) / 100,
                request_count=1,
            )
        )
    await db.commit()
    for ctx, total, assigned in ((a, 18, 10), (b, 175, 100)):
        raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(ctx.org_id))
        summary = (await raw_client.get("/api/usage/summary?period=7d")).json()
        assert summary["total_tokens"] == total
        assert summary["estimated_cost_usd"] == total / 100
        assert sum(item["total_tokens"] for item in summary["by_agent"]) == assigned


async def test_withdrawn_membership_hides_totals_and_agent_names(raw_client, db, billed):
    a, b = billed
    member = await db.get_one(OrganizationMember, (a.org_id, a.user_id))
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(a.org_id))
    assert (await raw_client.get("/api/usage/summary")).json()["total_tokens"] == 10
    member.status = "removed"
    await db.commit()
    for path in ("/api/usage/summary?period=7d", "/api/usage/daily?target_kind=agent"):
        assert (await raw_client.get(path)).status_code == 403
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(b.org_id))
    assert (await raw_client.get("/api/usage/summary")).json()["total_tokens"] == 100


async def test_legacy_calls_use_the_agent_company_without_guessing_an_organization(
    db, raw_client, billed
):
    a, b = billed
    await db.execute(
        update(TokenUsage).where(TokenUsage.prompt_tokens == 1).values(org_id=None, tenant_id=None)
    )
    await db.commit()
    for ctx, names, current in ((a, {"A", "A2"}, 2), (b, {"B"}, 99)):
        raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(ctx.org_id))
        summary = (await raw_client.get("/api/usage/summary?period=30d")).json()
        assert {row["agent_name"] for row in summary["by_agent"]} == names
        assert sum(row["total_tokens"] for row in summary["by_agent"]) == summary["total_tokens"]
        daily = await raw_client.get("/api/me/usage/daily?target_kind=agent")
        assert daily.status_code == 200
        assert sum(row["total_tokens_in"] for row in daily.json()) == current


async def test_company_suspension_and_restoration_follow_the_same_login(db, raw_client, billed):
    a, b = billed
    company = await db.get_one(Tenant, a.tenant_id)
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(a.org_id))
    company.status = "suspended"
    await db.commit()
    for path in ("/api/usage/summary", "/api/usage/daily?target_kind=model"):
        response = await raw_client.get(path)
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "tenant_suspended"
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(b.org_id))
    assert (await raw_client.get("/api/usage/summary")).json()["total_tokens"] == 100
    company.status = "active"
    await db.commit()
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(a.org_id))
    assert (await raw_client.get("/api/usage/summary")).json()["total_tokens"] == 10


async def test_no_active_organization_never_falls_back_to_unscoped_usage(db, raw_client, billed):
    a, _ = billed
    await db.execute(
        update(OrganizationMember)
        .where(OrganizationMember.user_id == a.user_id)
        .values(status="removed")
    )
    await db.commit()
    raw_client.cookies.delete(ACTIVE_ORG_COOKIE)
    for path in ("/api/usage/summary", "/api/usage/daily?target_kind=user"):
        response = await raw_client.get(path)
        assert response.status_code == 409
        assert response.json()["error"]["code"] == "no_organization"
