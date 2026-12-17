"""Restrict cross-organization accounting visibility to short aggregate queries."""

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import is_postgres
from app.models.execution_contract import CompanyCharge


@asynccontextmanager
async def accounting(db: AsyncSession) -> AsyncIterator[None]:
    if not is_postgres(db):
        yield
        return
    previous = await db.scalar(text("SELECT current_setting('app.execution_accounting',true)"))
    await db.execute(text("SELECT set_config('app.execution_accounting','on',true)"))
    try:
        yield
    finally:
        if db.is_active:
            await db.execute(
                text("SELECT set_config('app.execution_accounting',:old,true)"),
                {"old": previous or ""},
            )


def company_sum(tenant_id: UUID, start: date, end: date):
    return (
        select(func.coalesce(func.sum(CompanyCharge.amount_usd * CompanyCharge.direction), 0))
        .where(
            CompanyCharge.tenant_id == tenant_id,
            CompanyCharge.occurred_on >= start,
            CompanyCharge.occurred_on < end,
        )
        .scalar_subquery()
    )


async def company_cost(db: AsyncSession, tenant_id: UUID, start: date, end: date) -> Decimal:
    async with accounting(db):
        return Decimal(str(await db.scalar(select(company_sum(tenant_id, start, end))) or 0))
