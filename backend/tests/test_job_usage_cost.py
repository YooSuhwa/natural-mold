"""Memory, workflow and AI edit calls spend money, so they count toward spend limits."""

import logging
from collections.abc import Iterator
from decimal import Decimal

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Model
from app.models.organization import OrganizationMember
from app.models.token_usage import TokenUsage
from app.services import memory_consolidation, spend_flush
from app.services.memory_consolidation import Outcome, book_job_usage, usage_limited
from app.tenancy import limits
from tests.authz.e07_support import foreign_tenant
from tests.authz.h03_support import ME
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TestSession

SPENT = Outcome("ok", tokens_in=1000, tokens_out=100)


@pytest.fixture(autouse=True)
def _fresh(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.setattr(spend_flush, "async_session", TestSession)
    limits.reset_cache()
    yield
    limits.reset_cache()


async def _priced(db: AsyncSession, rate: str | None, *, tenant_id=None, provider="openai"):
    price = Decimal(rate) if rate else None
    db.add(
        Model(
            provider=provider,
            model_name="svc-model",
            display_name="Service",
            tenant_id=tenant_id,
            cost_per_input_token=price,
            cost_per_output_token=price,
        )
    )
    await db.commit()


async def _book(db: AsyncSession) -> TokenUsage:
    await ensure_unit_scope(db, ME)
    await db.commit()
    await book_job_usage(db, unit_context(ME.id), "svc-model", SPENT)
    return (await db.scalars(select(TokenUsage))).one()


async def test_a_job_that_spends_the_limit_stops_the_next_one(db: AsyncSession) -> None:
    await _priced(db, "0.001")
    await ensure_unit_scope(db, ME)
    member = await db.get_one(OrganizationMember, (TEST_ORG_ID, ME.id))
    member.monthly_spend_limit = Decimal("1.05")
    await db.commit()
    assert not await usage_limited(db, unit_context(ME.id))
    assert (await _book(db)).estimated_cost == Decimal("1.1")
    limits.reset_cache()
    assert await usage_limited(db, unit_context(ME.id))


async def test_the_company_price_wins_over_the_platform_price(db: AsyncSession) -> None:
    await _priced(db, "0.001")
    await _priced(db, "0.002", tenant_id=TEST_TENANT_ID)
    await _priced(db, "0.009", tenant_id=await foreign_tenant(db))
    assert (await _book(db)).estimated_cost == Decimal("2.2")


@pytest.mark.parametrize("rates", [[], [None], ["0.001", "0.002"]])
async def test_an_unknown_price_is_reported_and_not_recorded_as_free(
    db: AsyncSession, caplog: pytest.LogCaptureFixture, rates: list[str | None]
) -> None:
    """Two providers may sell the same model at different prices."""
    for provider, rate in zip(("openai", "openrouter"), rates, strict=False):
        await _priced(db, rate, provider=provider)
    with caplog.at_level(logging.WARNING, memory_consolidation.__name__):
        assert (await _book(db)).estimated_cost is None
    assert "svc-model" in caplog.text


@pytest.mark.parametrize("missing", ["input", "output"])
async def test_clearing_one_price_does_not_turn_unknown_or_old_charges_into_free_calls(
    db: AsyncSession, missing: str
) -> None:
    await _priced(db, "0.001")
    first = await _book(db)
    assert first.estimated_cost == Decimal("1.1")
    catalog = (await db.scalars(select(Model).where(Model.model_name == "svc-model"))).one()
    if missing == "input":
        catalog.cost_per_input_token = None
    else:
        catalog.cost_per_output_token = None
    await db.commit()
    context = unit_context(ME.id)
    await book_job_usage(db, context, "svc-model", Outcome("ok", tokens_in=2, tokens_out=1))
    catalog.cost_per_input_token = catalog.cost_per_output_token = Decimal(0)
    await db.commit()
    await book_job_usage(db, context, "svc-model", Outcome("ok", tokens_in=3, tokens_out=1))
    costs = {row.prompt_tokens: row.estimated_cost for row in await db.scalars(select(TokenUsage))}
    assert costs[2] is None
    assert costs[3] == Decimal(0)
    assert costs[1000] == Decimal("1.1")


async def test_no_tokens_means_no_usage_even_for_a_priced_model(db: AsyncSession) -> None:
    await _priced(db, "0.001")
    await ensure_unit_scope(db, ME)
    await db.commit()
    await book_job_usage(db, unit_context(ME.id), "svc-model", Outcome("skipped"))
    assert await db.scalar(select(TokenUsage)) is None
