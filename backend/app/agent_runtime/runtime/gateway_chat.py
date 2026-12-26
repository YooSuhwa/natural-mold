"""Bind the caller's already authorized model routes to one run's gateway clients."""

from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from decimal import Decimal
from typing import Any

from langchain_core.language_models import BaseChatModel, ModelProfile

from app.agent_runtime.lease_model_factory import LeaseOwnedModel
from app.agent_runtime.runtime.direct_stream_retry import configured_attempts
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.stream_retry_authority import check_stream_attempt
from app.guardrails.events import parse_uuid
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, NullLedger, Route
from app.llm_gateway.credentials import gateway_enabled, guard_for_call
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.lifetime import lifetime_active, model_run_id, register_model
from app.llm_gateway.transports import direct


def purpose_for(cfg: AgentConfig) -> str:
    return cfg.run_path if cfg.run_path in {"trigger", "api"} else "chat"


def chat_enabled(cfg: AgentConfig, purpose: str | None = None) -> bool:
    return (
        cfg.runtime_profile == "standard"
        and cfg.provider != "e2e_scripted"
        and cfg.room_execution is None
        and (lifetime_active() or cfg.staged_models is not None)
        and gateway_enabled(purpose or purpose_for(cfg))
    )


def limits_for(cfg: AgentConfig) -> Limits:
    return Limits(per_route=configured_attempts(cfg.middleware_configs))


def chat_guard(spec: CallSpec, route: Route, *, limits: Limits, **options: Any) -> GatewayGuard:
    return guard_for_call(spec, route, limits=limits, ledger=NullLedger(), **options)


def chat_model(guard: GatewayGuard, **params: Any) -> LeaseOwnedModel:
    return direct.chat_model(guard, **params)


@asynccontextmanager
async def _admit(*_args: Any, **_kwargs: Any) -> AsyncIterator[None]:
    await check_stream_attempt()
    yield


def _price(value: object) -> Decimal | None:
    return Decimal(str(value)) if value is not None else None


def chat_route(cfg: AgentConfig, entry: Mapping[str, Any], key: str, *, primary: bool) -> Route:
    catalog = cfg.model_catalog if primary else entry.get("catalog") or {}
    credential_id = entry.get("resolved_credential_id")
    if primary or "api_key" not in entry:
        credential_id = cfg.resolved_model_credential_id or cfg.llm_credential_id
    return Route(
        provider=entry["provider"],
        model_name=entry["model_name"],
        api_key=key,
        base_url=entry.get("base_url"),
        model_id=parse_uuid(cfg.model_id if primary else entry.get("model_id")),
        credential_id=parse_uuid(credential_id),
        input_price=_price(
            catalog.get("cost_per_input_token", cfg.cost_per_input_token if primary else None)
        ),
        output_price=_price(
            catalog.get("cost_per_output_token", cfg.cost_per_output_token if primary else None)
        ),
        cache_read_price=_price(catalog.get("cost_per_cache_read_token")),
        cache_write_price=_price(catalog.get("cost_per_cache_write_token")),
        max_output_tokens=catalog.get("max_output_tokens"),
    )


def build_candidate(
    cfg: AgentConfig,
    entry: Mapping[str, Any],
    key: str,
    *,
    primary: bool,
    purpose: str | None = None,
    params: Mapping[str, Any] | None = None,
) -> BaseChatModel:
    purpose = purpose or purpose_for(cfg)
    route = chat_route(cfg, entry, key, primary=primary)
    catalog = cfg.model_catalog if primary else entry.get("catalog") or {}
    options = dict(params or {})
    options.pop("_moldy_single_send", None)
    options.pop("allow_env_fallback", None)
    options["context_window"] = catalog.get("context_window") or (
        cfg.context_window if primary else None
    )
    spec = CallSpec(
        purpose,
        cfg.org_context.tenant_id,
        cfg.org_context.org_id,
        cfg.org_context.user_id,
        agent_id=parse_uuid(cfg.usage_root_agent_id or cfg.agent_id),
        run_id=parse_uuid(cfg.conversation_run_id) or model_run_id(),
        max_output_tokens=options.get("max_tokens"),
    )
    guard = chat_guard(
        spec,
        route,
        limits=Limits(1, 1) if purpose == "chat_refusal_retry" else limits_for(cfg),
        permit_opener=_admit,
        current_run=model_run_id,
    )
    owned = chat_model(guard, **options)
    if cfg.staged_models is not None and not lifetime_active():
        model = cfg.staged_models.add(owned)
    else:
        model = register_model(owned)
    profile: ModelProfile = {**(model.profile or {})}
    if isinstance(vision := catalog.get("supports_vision"), bool):
        profile["image_inputs"] = vision
    if isinstance(tools := catalog.get("supports_function_calling"), bool):
        profile["tool_calling"] = tools
    if profile:
        model.profile = profile
    return model
