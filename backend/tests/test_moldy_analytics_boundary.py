from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.daily_spend_agent import DailySpendAgent
from app.models.daily_spend_user import DailySpendUser
from tests.authz.agent_route_fixture import seed_agent
from tests.authz.e09_support import acting_as
from tests.authz.h03_support import OTHER, TEST_ORG_ID, grant_org_role, seed_world
from tests.conftest import TEST_USER_ID
from tests.test_dashboard_analytics import BASE, SCOPE, grant, record
from tests.test_moldy_sessions import SESSIONS, request
from tests.test_moldy_sessions import configured as configured


@pytest.fixture
async def managed_pair(db: AsyncSession, client: AsyncClient, configured: UUID) -> tuple[str, str]:
    named = await seed_agent(owner=TEST_USER_ID, name="몰디")
    await grant(db, role="admin")
    created = await client.post(SESSIONS, json=request())
    assert created.status_code == 200
    managed = created.json()["agent_id"]
    assert managed != named
    await record(db, UUID(named), tokens=3, cost="0.01")
    await record(db, UUID(managed), tokens=90, cost="0.09", linked=True)
    db.add(
        DailySpendUser(
            date=datetime.now(UTC).date(),
            user_id=TEST_USER_ID,
            total_tokens_in=93,
            total_tokens_out=0,
            total_cost_usd=Decimal("0.10"),
            request_count=2,
            **SCOPE,
        )
    )
    await db.commit()
    return named, managed


async def test_analytics_excludes_managed_home_without_hiding_namesakes(
    client: AsyncClient, managed_pair: tuple[str, str]
) -> None:
    named, managed = managed_pair
    for scope in ("self", "agent", "org"):
        regular = await client.get(f"{BASE}/agents/{named}/performance?scope={scope}")
        assert regular.status_code == 200
        assert regular.json()["started"] == 1
        for view in ("performance", "runs"):
            denied = await client.get(f"{BASE}/agents/{managed}/{view}?scope={scope}")
            assert denied.status_code == 404
            assert managed not in denied.text
    listing = await client.get(f"{BASE}/agents?scope=org")
    assert listing.status_code == 200
    assert [row["id"] for row in listing.json()["items"]] == [named]
    summary = await client.get(f"{BASE}/overview?scope=org")
    assert summary.status_code == 200
    assert [summary.json()[k] for k in ("active", "eligible", "started")] == [1, 1, 1]
    orgs = await client.get(f"{BASE}/organizations?scope=org")
    assert orgs.status_code == 200
    assert sum(row["started"] for row in orgs.json()["items"]) == 1


async def test_managed_spend_counts_toward_personal_total_only(
    client: AsyncClient, managed_pair: tuple[str, str]
) -> None:
    named, managed = managed_pair
    personal = await client.get("/api/usage/summary?period=7d")
    assert personal.status_code == 200
    assert personal.json()["total_tokens"] == 93
    assert Decimal(str(personal.json()["estimated_cost_usd"])) == Decimal("0.10")
    assert managed not in personal.text
    assert [(r["agent_id"], r["total_tokens"]) for r in personal.json()["by_agent"]] == [(named, 3)]


async def test_agent_and_model_usage_keep_different_scopes(
    db: AsyncSession, managed_pair: tuple[str, str]
) -> None:
    from app.services.usage_caller_breakdown import own_daily_rows

    named, _ = managed_pair
    today = datetime.now(UTC).date()
    agents = await own_daily_rows(
        db,
        user_id=TEST_USER_ID,
        axis="agent",
        target_id=None,
        from_date=today,
        to_date=today,
        by_target=True,
    )
    assert [(str(r.target_id), r.total_tokens_in) for r in agents] == [(named, 3)]
    models = await own_daily_rows(
        db,
        user_id=TEST_USER_ID,
        axis="model",
        target_id=None,
        from_date=today,
        to_date=today,
        by_target=False,
    )
    assert sum(r.total_tokens_in for r in models) == 93


async def test_org_admin_sees_billed_totals_without_naming_another_users_managed_agent(
    db: AsyncSession, client: AsyncClient, test_app: FastAPI, managed_pair: tuple[str, str]
) -> None:
    named, managed = managed_pair
    await seed_world(db)
    await grant_org_role(db, OTHER.id, "admin")
    for target, tokens, cost in [(named, 3, "0.01"), (managed, 90, "0.09")]:
        db.add(
            DailySpendAgent(
                date=datetime.now(UTC).date(),
                agent_id=UUID(target),
                total_tokens_in=tokens,
                total_tokens_out=0,
                total_cost_usd=Decimal(cost),
                request_count=1,
                **SCOPE,
            )
        )
    await db.commit()
    url = f"/api/orgs/{TEST_ORG_ID}/usage"
    with acting_as(test_app, OTHER, TEST_ORG_ID):
        totals = await client.get(url)
        members = await client.get(f"{url}/members")
        agents = await client.get(f"{url}/agents")
    assert totals.status_code == members.status_code == agents.status_code == 200
    for response in (totals, members, agents):
        assert managed not in response.text
    assert totals.json()["request_count"] == 2
    assert totals.json()["total_tokens_in"] == 93
    assert Decimal(str(totals.json()["total_cost_usd"])) == Decimal("0.10")
    member = next(row for row in members.json()["items"] if row["user_id"] == str(TEST_USER_ID))
    assert member["total_tokens_in"] == 93 and member["request_count"] == 2
    assert Decimal(str(member["total_cost_usd"])) == Decimal("0.10")
    [visible] = agents.json()["items"]
    assert visible["agent_id"] == named and visible["agent_name"] == "몰디"
    assert visible["total_tokens_in"] == 3 and visible["request_count"] == 1
    assert Decimal(str(visible["total_cost_usd"])) == Decimal("0.01")
