from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import settings
from app.database import SessionTenant, tenant_session
from app.llm_gateway.contracts import Failure, LLMErrorKind, Route
from app.llm_gateway.health import RouteHealth
from app.llm_gateway.registry import routes_for
from app.models.credential import Credential
from app.models.llm_route import LlmRoute, LlmRouteHealth
from app.models.model import Model
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab


@pytest.fixture(scope="module")
def lab():
    with rls_lab() as ready:
        yield ready


@pytest.fixture
async def sessions(lab: RlsLab, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    engine = create_async_engine(async_url(lab.app_url))
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


async def test_only_one_worker_probes_an_excluded_route(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    health = RouteHealth(sessions)
    now = datetime.now(UTC)
    target = Route("openai", "shared", "", credential_id=uuid4())
    other = Route("openai", "other", "", credential_id=uuid4())
    await asyncio.gather(
        *(
            health.record(target, Failure(LLMErrorKind.SERVER, status=503), now=now)
            for _ in range(5)
        )
    )
    closed = await health.select([target, other], now=now)
    assert closed and closed.index == 1
    now += timedelta(seconds=60)
    choices = await asyncio.gather(*(health.select([target, other], now=now) for _ in range(10)))
    [leader] = [choice for choice in choices if choice and choice.index == 0]
    assert leader.once and all(choice for choice in choices)
    await health.record(target, None, probe=leader, now=now)
    resumed = await health.select([target, other], now=now)
    assert resumed and resumed.index == 0 and not resumed.once


async def test_route_visibility_and_default_address_uniqueness(
    lab: RlsLab,
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    customer = SessionTenant(lab.tenant_a)
    model = Model(tenant_id=lab.tenant_a, provider="openai", model_name="visible", display_name="A")
    key = Credential(
        tenant_id=lab.tenant_a,
        scope="tenant",
        definition_key="openai",
        name="test",
        data_encrypted="synthetic",
        key_id="test",
        is_system=True,
    )
    async with tenant_session(customer, maker=sessions) as db:
        db.add_all([key, model])
        await db.flush()
        target = LlmRoute(
            tenant_id=lab.tenant_a,
            model_id=model.id,
            credential_id=key.id,
            provider=model.provider,
            model_name=model.model_name,
        )
        db.add(target)
        await db.commit()
        assert (await routes_for(db, lab.tenant_a, [model.id]))[model.id][0].id == target.id
        db.add(
            LlmRoute(
                tenant_id=lab.tenant_a,
                model_id=model.id,
                credential_id=key.id,
                provider=model.provider,
                model_name=model.model_name,
            )
        )
        with pytest.raises(IntegrityError, match="uq_llm_routes_target"):
            await db.flush()
        await db.rollback()

    await RouteHealth(sessions).record(
        Route("openai", "visible", "", credential_id=uuid4()), Failure(LLMErrorKind.CONNECT)
    )
    async with tenant_session(SessionTenant(lab.tenant_b), maker=sessions) as db:
        assert await db.scalar(select(LlmRoute.id)) is None
        assert await db.scalar(select(LlmRouteHealth.scope_key)) is None
