"""Bind the caller's authorized credential and the published prices to one send."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import aclosing, asynccontextmanager
from typing import TYPE_CHECKING, Any
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.model import Model

from . import transports
from .attempts import Limits
from .contracts import CallSpec, Ledger, LogicalCall, Route
from .guard import LOGICAL_CALL, GatewayGuard
from .health import RouteHealth
from .ledger import PostgresLedger

if TYPE_CHECKING:
    from app.services.system_credential_resolver import ResolvedSystemModel


def gateway_enabled(purpose: str, provider: str | None = None) -> bool:
    """The scripted E2E model answers in process, so it has no destination to send to."""
    return provider != "e2e_scripted" and purpose in (
        item.strip() for item in settings.llm_gateway_callers.split(",") if item.strip()
    )


def model_route(
    model: Model,
    api_key: str,
    *,
    credential_id: UUID | None = None,
    base_url: str | None = None,
) -> Route:
    return Route(
        model.provider,
        model.model_name,
        api_key,
        base_url=base_url or model.base_url,
        model_id=model.id,
        credential_id=credential_id,
        input_price=model.cost_per_input_token,
        output_price=model.cost_per_output_token,
        cache_read_price=model.cost_per_cache_read_token,
        cache_write_price=model.cost_per_cache_write_token,
        max_output_tokens=model.max_output_tokens,
    )


async def system_catalog_model(
    db: AsyncSession, tenant_id: UUID, resolved: ResolvedSystemModel
) -> Model | None:
    """Only an unambiguous catalog match can supply rates and model attribution."""
    rows = (
        await db.scalars(
            select(Model)
            .where(
                Model.provider == resolved.provider,
                Model.model_name == resolved.model_name,
                Model.kind == "chat",
                Model.base_url == resolved.base_url,
                Model.tenant_id == (tenant_id if resolved.tenant_credential else None),
            )
            .limit(2)
        )
    ).all()
    return rows[0] if len(rows) == 1 else None


def system_route(resolved: ResolvedSystemModel, catalog: Model | None) -> Route:
    """A service setting owns its address even if the catalog supplies its rates."""
    return Route(
        resolved.provider,
        resolved.model_name,
        resolved.api_key or "",
        base_url=resolved.base_url,
        model_id=catalog.id if catalog else None,
        credential_id=resolved.credential_id,
        input_price=catalog.cost_per_input_token if catalog else None,
        output_price=catalog.cost_per_output_token if catalog else None,
        cache_read_price=catalog.cost_per_cache_read_token if catalog else None,
        cache_write_price=catalog.cost_per_cache_write_token if catalog else None,
        max_output_tokens=catalog.max_output_tokens if catalog else None,
    )


def guard_for_call(
    spec: CallSpec,
    route: Route,
    *,
    limits: Limits = Limits(),
    ledger: Ledger | None = None,
    **options: Any,
) -> GatewayGuard:
    if ledger is None:
        ledger = PostgresLedger(limits=settings.llm_gateway_reserve)
    if spec.purpose not in {
        "health_check",
        "model_test",
        "credential_test",
        "list_models",
        "skill_eval_paid",
    }:
        options.setdefault("health", RouteHealth())
    return GatewayGuard.of(spec, route, ledger, limits=limits, **options)


async def service_guard(
    spec: CallSpec, route: Route, *, limits: Limits, ledger: Ledger | None = None
) -> GatewayGuard:
    from .registry import service_route

    destination, selection = await service_route(spec, route)
    return guard_for_call(spec, destination, limits=limits, ledger=ledger, preselected=selection)


@asynccontextmanager
async def auxiliary_chat(
    spec: CallSpec,
    route: Route,
    *,
    enabled: bool,
    ledger: Ledger | None = None,
    logical_id: UUID | None = None,
    **params: Any,
) -> AsyncIterator[BaseChatModel]:
    """One owner per physical invocation. A repair prompt starts a new logical call."""
    single = spec.purpose in {"followup", "room_router", "private_chat"}
    if not enabled and spec.purpose != "model_routing":
        from app.agent_runtime.model_factory import create_chat_model

        yield create_chat_model(
            route.provider,
            route.model_name,
            route.api_key or None,
            route.base_url,
            allow_env_fallback=False,
            _moldy_single_send=single,
            **params,
        )
        return
    limits = (
        Limits(3, 3)
        if spec.purpose in {"memory", "workflow_node", "workflow_edit"}
        else Limits(1, 1)
    )
    guard = await service_guard(spec, route, limits=limits, ledger=ledger)
    transport = (
        transports.chat_model
        if enabled and spec.purpose != "model_test"
        else transports.direct.chat_model
    )
    previous = LOGICAL_CALL.set(LogicalCall(logical_id) if logical_id else None)
    try:
        async with aclosing(transport(guard, **params)) as owned:
            yield owned.model
    finally:
        LOGICAL_CALL.reset(previous)
