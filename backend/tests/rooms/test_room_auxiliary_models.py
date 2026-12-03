from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_auxiliary_models import RoomAuxiliaryModels, RoomAuxiliaryRoute
from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.runtime.models import _resolve_middleware_model_params
from app.exceptions import AppError
from app.models.model import Model


async def test_configured_selector_rechecks_and_sends_once_per_admission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wire: list[httpx.Request] = []

    async def unavailable(_transport: Any, request: httpx.Request) -> httpx.Response:
        wire.append(request)
        return httpx.Response(503, json={"error": {"message": "unavailable"}})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", unavailable)
    guard = object.__new__(RoomCallGuard)
    verify = AsyncMock(side_effect=[None, PermissionError("revoked")])
    monkeypatch.setattr(guard, "verify", verify)
    route = RoomAuxiliaryRoute("openai", "room-selector", "https://selector.test/v1")
    model_id = uuid4()
    models = RoomAuxiliaryModels(guard, {"openai:room-selector": (model_id, route)})
    [config] = _resolve_middleware_model_params(
        [{"type": "llm_tool_selector", "params": {"model": "openai:room-selector"}}],
        {"openai": "room-selector-key"},
        base_urls={"openai": route.base_url},
        room_models=models,
    )
    model = config["params"]["model"]
    from openai import InternalServerError

    with pytest.raises(InternalServerError):
        await model.ainvoke("first selection")
    with pytest.raises(PermissionError, match="revoked"):
        await model.ainvoke("second selection")
    assert verify.await_count == 2
    verify.assert_awaited_with(before_model=True, model_id=model_id, auxiliary_model=route)
    assert [str(r.url) for r in wire] == ["https://selector.test/v1/chat/completions"]
    assert wire[0].headers["authorization"] == "Bearer room-selector-key"


async def test_room_selector_catalog_revocation_does_not_become_unknown_price(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime import room_model_connections

    catalog = AsyncMock()
    monkeypatch.setattr(room_model_connections, "require_room_model_catalog", catalog)
    row = Model(
        provider="openai",
        model_name="selector",
        display_name="Selector",
        base_url="https://selector.test/v1/",
    )
    db.add(row)
    await db.flush()
    tenant = uuid4()
    route = RoomAuxiliaryRoute("openai", "selector", "https://selector.test/v1")
    context: Any = SimpleNamespace(tenant_id=tenant)
    actor: Any = SimpleNamespace(identity=object())
    assert await route.catalog_id(db, tenant) == row.id
    await route.recheck(db, context, actor, row.id)
    assert catalog.await_args is not None
    assert catalog.await_args.args[-1] == (row.id,)

    await db.delete(row)
    await db.flush()
    with pytest.raises(AppError):
        await route.catalog_id(db, tenant)
    with pytest.raises(AppError):
        await route.recheck(db, context, actor, row.id)
    assert catalog.await_count == 1


@pytest.mark.parametrize(
    ("config", "name"),
    [
        ({"type": "llm_tool_selector", "params": {"model": "openai:room-select"}}, "room-select"),
        ({"type": "openai_moderation", "params": {}}, "omni-moderation-latest"),
        ({"type": "openai_moderation", "params": {"model": "room-moderate"}}, "room-moderate"),
    ],
)
async def test_room_auxiliary_routes_require_registered_model_before_pricing(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    config: dict[str, Any],
    name: str,
) -> None:
    from contextlib import asynccontextmanager

    from app.agent_runtime import room_auxiliary_models as aux

    @asynccontextmanager
    async def session(_ctx: Any):
        yield db

    monkeypatch.setattr(aux, "tenant_session", session)
    cfg: Any = SimpleNamespace(provider="openai", base_url="https://aux.test/v1")
    parent = SimpleNamespace(provider="openai", model_name="parent")
    room_guard: Any = SimpleNamespace(
        policy=SimpleNamespace(models=(parent,)),
        context=SimpleNamespace(tenant_id=uuid4()),
    )
    # An unregistered alias is rejected before a pricing policy or provider is consulted.
    with pytest.raises(AppError):
        await aux.room_auxiliary_models([config], cfg, room_guard)
    model = Model(provider="openai", model_name=name, display_name=name, base_url=cfg.base_url)
    db.add(model)
    await db.flush()
    models = await aux.room_auxiliary_models([config], cfg, room_guard)
    assert models.routes[f"openai:{name}"] == (
        model.id,
        RoomAuxiliaryRoute(cfg.provider, name, cfg.base_url),
    )
