"""Catalog rates for system calls, including jobs without a resolved provider."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Model

type Rates = tuple[Decimal | None, Decimal | None]


async def system_model_rates(
    db: AsyncSession, tenant_id: UUID, model_name: str, *, provider: str | None = None
) -> tuple[Rates, Rates]:
    """The input and output rates, and the rates of cache reads and writes."""
    query = select(
        Model.tenant_id,
        Model.cost_per_input_token,
        Model.cost_per_output_token,
        Model.cost_per_cache_read_token,
        Model.cost_per_cache_write_token,
    ).where(
        Model.kind == "chat",
        Model.model_name == model_name,
        or_(Model.tenant_id == tenant_id, Model.tenant_id.is_(None)),
    )
    if provider is not None:
        query = query.where(Model.provider == provider)
    rows = (await db.execute(query)).all()
    preferred = [row for row in rows if row.tenant_id is not None] or rows
    prices = {(row.cost_per_input_token, row.cost_per_output_token) for row in preferred}
    cached = {(row.cost_per_cache_read_token, row.cost_per_cache_write_token) for row in preferred}
    return (
        prices.pop() if len(prices) == 1 else (None, None),
        cached.pop() if len(cached) == 1 else (None, None),
    )
