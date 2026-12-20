"""D01 acceptance example for the two existing usage readers at 85ef03a24.

Run with the repository's isolated backend pytest fixtures. No external services.
The current 7d/30d cases are expected to fail until the period is applied.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.daily_spend_agent import DailySpendAgent
from app.models.daily_spend_user import DailySpendUser
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.test_usage_service import _seed_agent, _seed_usage, _seed_user_and_model


@pytest.mark.asyncio
@pytest.mark.parametrize("record_shape", ["legacy", "linked", "mixed"])
@pytest.mark.parametrize("period", ["7d", "30d", "90d", None, "all"])
async def test_usage_period_d01(
    db: AsyncSession,
    client: AsyncClient,
    record_shape: str,
    period: str | None,
) -> None:
    now = datetime.now(UTC)
    old = now - timedelta(days=45)
    user_id, model_id = await _seed_user_and_model(db)
    agent_id = await _seed_agent(db, user_id, model_id)

    await _seed_usage(db, agent_id, prompt=90, completion=10, cost=1.00)
    await db.flush()
    await db.execute(
        update(TokenUsage).where(TokenUsage.agent_id == agent_id).values(created_at=old)
    )
    await db.execute(
        update(DailySpendAgent).where(DailySpendAgent.agent_id == agent_id).values(date=old.date())
    )
    await db.execute(
        update(DailySpendUser).where(DailySpendUser.user_id == user_id).values(date=old.date())
    )
    await _seed_usage(db, agent_id, prompt=2, completion=1, cost=0.01)
    await db.flush()
    await db.execute(
        update(DailySpendAgent)
        .where(DailySpendAgent.agent_id == agent_id, DailySpendAgent.date != old.date())
        .values(date=now.date())
    )
    await db.execute(
        update(DailySpendUser)
        .where(DailySpendUser.user_id == user_id, DailySpendUser.date != old.date())
        .values(date=now.date())
    )
    rows = (await db.scalars(select(TokenUsage).where(TokenUsage.agent_id == agent_id))).all()
    assert len(rows) == 2
    for row in rows:
        row.tenant_id = TEST_TENANT_ID
        row.org_id = TEST_ORG_ID
        row.created_at = old if row.total_tokens == 100 else now
        if record_shape == "linked" or (record_shape == "mixed" and row.total_tokens == 100):
            db.add(
                SpendEvent(
                    tenant_id=TEST_TENANT_ID,
                    org_id=TEST_ORG_ID,
                    event_id=uuid4(),
                    usage_id=row.id,
                    user_id=user_id,
                    agent_id=agent_id,
                    model_id=model_id,
                    spent_on=row.created_at.date(),
                    settled_at=row.created_at,
                    request_count=1,
                    tokens_in=row.prompt_tokens,
                    tokens_out=row.completion_tokens,
                    cost_usd=row.estimated_cost,
                )
            )
    await db.commit()

    suffix = f"?period={period}" if period else ""
    usage = await client.get(f"/api/agents/{agent_id}/usage{suffix}")
    summary = await client.get(f"/api/usage/summary{suffix}")
    assert usage.status_code == summary.status_code == 200
    whole, mine = usage.json(), summary.json()
    assert whole["period"] == mine["period"] == (period or "all")
    items = [item for item in mine["by_agent"] if item["agent_id"] == str(agent_id)]
    assert len(items) == 1
    actual = {
        "agent": (whole["total_tokens"], Decimal(str(whole["estimated_cost_usd"]))),
        "personal": (mine["total_tokens"], Decimal(str(mine["estimated_cost_usd"]))),
        "personal_by_agent": (items[0]["total_tokens"], Decimal(str(items[0]["estimated_cost"]))),
    }
    expected = (3, Decimal("0.01")) if period in ("7d", "30d") else (103, Decimal("1.01"))
    assert actual == dict.fromkeys(actual, expected)


@pytest.mark.asyncio
async def test_invalid_period_does_not_widen_usage(client: AsyncClient, db: AsyncSession):
    user, model = await _seed_user_and_model(db)
    agent = await _seed_agent(db, user, model)
    await db.commit()
    for route in (f"/api/agents/{agent}/usage", "/api/usage/summary"):
        assert (await client.get(f"{route}?period=365d")).status_code == 422
