"""Explicit company opt-in for the office HTTP tests."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.feature_settings import ROOM_OFFICE, with_feature
from app.models.organization import Tenant
from tests.rooms.direct_work_fixture import DirectWork, make_direct_work


async def enable_office(db: AsyncSession, tenant_id: UUID) -> None:
    tenant = await db.get_one(Tenant, tenant_id)
    tenant.settings = with_feature(tenant.settings, ROOM_OFFICE, True)
    await db.commit()


async def make_office_work(db: AsyncSession, *, agent_count: int = 1) -> DirectWork:
    work = await make_direct_work(db, agent_count=agent_count)
    await enable_office(db, work.actor.tenant_id)
    return work
