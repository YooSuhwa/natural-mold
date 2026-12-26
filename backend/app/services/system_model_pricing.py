"""Catalog rates for system calls, including jobs without a resolved provider."""

from decimal import Decimal
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model import Model


async def system_model_rates(
    db: AsyncSession, tenant_id: UUID, model_name: str, *, provider: str | None = None
) -> tuple[Decimal | None, Decimal | None]:
    query = select(Model.tenant_id, Model.cost_per_input_token, Model.cost_per_output_token).where(
        Model.kind == "chat",
        Model.model_name == model_name,
        or_(Model.tenant_id == tenant_id, Model.tenant_id.is_(None)),
    )
    if provider is not None:
        query = query.where(Model.provider == provider)
    rows = (await db.execute(query)).all()
    preferred = [row for row in rows if row.tenant_id is not None] or rows
    prices = {(row.cost_per_input_token, row.cost_per_output_token) for row in preferred}
    return prices.pop() if len(prices) == 1 else (None, None)
