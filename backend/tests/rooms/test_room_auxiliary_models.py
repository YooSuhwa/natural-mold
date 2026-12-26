import json
from functools import partial
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock, call
from uuid import uuid4

import httpx
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_auxiliary_models import RoomAuxiliaryModels, RoomAuxiliaryRoute
from app.agent_runtime.room_call_guard import RoomCallGuard
from app.agent_runtime.runtime import gateway_chat
from app.agent_runtime.runtime.models import _resolve_middleware_model_params
from app.agent_runtime.runtime_config import AgentConfig
from app.exceptions import AppError
from app.llm_gateway.lifetime import model_lifetime
from app.models.model import Model
from tests.authz.lease_provider_wire import install_wire
from tests.llm_gateway.fakes import Notes, no_wait
from tests.rooms.test_room_model_questions import _authority


@pytest.mark.parametrize("retry", [False, True], ids=["next-invocation", "default-retry"])
async def test_configured_selector_rechecks_and_sends_once_per_admission(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, retry: bool
) -> None:
    from openai import InternalServerError

    room = await _authority(db, controls=True)
    guard = RoomCallGuard(room, Mock())
    verify = AsyncMock(spec=guard.verify, side_effect=[None, PermissionError("revoked")])
    monkeypatch.setattr(guard, "verify", verify)
    route = RoomAuxiliaryRoute("openai", "room-selector", "https://selector.test/v1")
    assert route.base_url is not None
    model_id = uuid4()
    models = RoomAuxiliaryModels(guard, {"openai:room-selector": (model_id, route)})
    notes = Notes()
    wire: list[httpx.Request] = []
    admission = call(before_model=True, model_id=model_id, auxiliary_model=route)

    def unavailable(request: httpx.Request, lib: ModuleType) -> httpx.Response:
        assert verify.await_args_list == [admission]
        wire.append(request)
        return lib.Response(503, json={"error": {"message": "unavailable"}})

    install_wire(monkeypatch).handler = unavailable
    monkeypatch.setattr(
        gateway_chat,
        "guard_for_call",
        partial(gateway_chat.guard_for_call, ledger=notes, health=None, sleep=no_wait),
    )
    cfg = AgentConfig(
        provider="openai",
        model_name="primary",
        api_key="room-selector-key",
        base_url=route.base_url,
        system_prompt="",
        tools_config=[],
        thread_id=str(room.conversation_id),
        org_context=room,
        user_id=str(room.user_id),
        agent_id=str(room.agent_id),
        conversation_run_id=str(room.run_id),
        middleware_configs=None
        if retry
        else [{"type": "model_retry", "params": {"max_retries": 0}}],
    )
    async with model_lifetime():
        [config] = _resolve_middleware_model_params(
            [{"type": "llm_tool_selector", "params": {"model": "openai:room-selector"}}],
            {"openai": cfg.api_key},
            base_urls={"openai": route.base_url},
            room_models=models,
            cfg=cfg,
        )
        model = config["params"]["model"]
        if not retry:
            with pytest.raises(InternalServerError):
                await model.ainvoke("first selection")
        with pytest.raises(PermissionError, match="revoked"):
            await model.ainvoke("selection with a second admission")

    assert verify.await_args_list == [admission, admission]
    assert [str(r.url) for r in wire] == ["https://selector.test/v1/chat/completions"]
    assert json.loads(wire[0].content)["model"] == "room-selector"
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
