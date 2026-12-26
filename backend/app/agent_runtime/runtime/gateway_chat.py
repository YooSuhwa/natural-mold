"""Bind the caller's already authorized model routes to one run's gateway clients."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING, Any

from langchain_core.language_models import BaseChatModel, ModelProfile

from app.agent_runtime.fallback_credentials import same_route
from app.agent_runtime.lease_model_factory import LeaseOwnedModel
from app.agent_runtime.runtime.direct_stream_retry import configured_attempts
from app.agent_runtime.runtime_config import AgentConfig
from app.exceptions import AppError
from app.guardrails.events import parse_uuid
from app.llm_gateway import transports
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import CallSpec, Route
from app.llm_gateway.credentials import gateway_enabled, guard_for_call
from app.llm_gateway.gates import RoomPermit, ordinary_permit
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.key_reference import gateway_address
from app.llm_gateway.lifetime import lifetime_active, model_run_id, register_model

if TYPE_CHECKING:
    from app.agent_runtime.room_auxiliary_models import RoomAuxiliaryModels


class MiddlewareModelCredentialRequiredError(AppError):
    """Raised when middleware model config has no user-owned provider key."""

    def __init__(self, provider: str) -> None:
        super().__init__(
            code="middleware_model_credential_required",
            message=(
                f"미들웨어 모델({provider})을 현재 에이전트의 모델 경로에서 사용할 수 없습니다. "
                "미들웨어 모델을 에이전트와 같은 제공자로 지정하고 에이전트에 연결된 "
                "자격증명을 확인해 주세요."
            ),
            status=422,
        )


def _model_chain(cfg: AgentConfig) -> list[dict[str, Any]]:
    chain: list[dict[str, Any]] = [
        {
            "provider": cfg.provider,
            "model_name": cfg.model_name,
            "base_url": cfg.base_url,
        }
    ]
    chain.extend(cfg.model_fallback_chain or [])
    return chain


def _candidate_key(cfg: AgentConfig, entry: dict[str, Any]) -> str | None:
    inherited = "api_key" not in entry and same_route(cfg.provider, cfg.base_url, entry)
    value = cfg.api_key if inherited else entry.get("api_key")
    if inherited and value is None:
        return None
    if value == "":
        reference = (
            cfg.resolved_model_credential_id or cfg.llm_credential_id
            if inherited
            else entry.get("resolved_credential_id")
        )
        if parse_uuid(reference) and gateway_address(entry["provider"], entry.get("base_url")):
            return ""
    if isinstance(value, str) and value:
        return value
    raise MiddlewareModelCredentialRequiredError(entry["provider"])


def purpose_for(cfg: AgentConfig) -> str:
    return cfg.run_path if cfg.run_path in {"trigger", "api"} else "chat"


def chat_enabled(cfg: AgentConfig, purpose: str | None = None) -> bool:
    return (
        cfg.runtime_profile == "standard"
        and cfg.provider != "e2e_scripted"
        and (cfg.room_execution is None or gateway_enabled("chat_lease"))
        and (lifetime_active() or cfg.staged_models is not None)
        and gateway_enabled(purpose or purpose_for(cfg))
    )


def limits_for(cfg: AgentConfig) -> Limits:
    return Limits(per_route=configured_attempts(cfg.middleware_configs))


def chat_guard(spec: CallSpec, route: Route, *, limits: Limits, **options: Any) -> GatewayGuard:
    return guard_for_call(spec, route, limits=limits, **options)


def chat_model(guard: GatewayGuard, **params: Any) -> LeaseOwnedModel:
    return transports.chat_model(guard, **params)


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
        api_key=""
        if credential_id and gateway_address(entry["provider"], entry.get("base_url"))
        else key,
        base_url=entry.get("base_url"),
        model_id=parse_uuid(cfg.model_id if primary else entry.get("model_id")),
        credential_id=parse_uuid(credential_id),
        registration_id=parse_uuid(catalog.get("registered_route_id")),
        registration_version=catalog.get("registered_route_version"),
        credential_version=(
            cfg.resolved_model_credential_version
            if primary
            else entry.get("resolved_credential_version")
        ),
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
    room_models: RoomAuxiliaryModels | None = None,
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
    permit: Any = ordinary_permit
    if room_models is not None:
        auxiliary_id, auxiliary = room_models.routes[f"{route.provider}:{route.model_name}"]
        route = replace(route, model_id=auxiliary_id)
        permit = RoomPermit(room_models.guard, auxiliary_id, auxiliary)
    elif cfg.room_execution is not None:
        from app.agent_runtime.room_call_guard import RoomCallGuard

        room_guard = RoomCallGuard.for_config(cfg)
        if room_guard is None or route.model_id is None:
            raise PermissionError("room_model_requires_authority")
        permit = RoomPermit(room_guard, route.model_id)
    guard = chat_guard(
        spec,
        route,
        limits=Limits(1, 1) if purpose == "chat_refusal_retry" else limits_for(cfg),
        permit_opener=permit,
        current_run=model_run_id,
    )
    owned = chat_model(guard, **options)
    if cfg.staged_models is not None and not lifetime_active():
        model = cfg.staged_models.add(owned)
    else:
        model = register_model(owned)
    return apply_catalog_profile(model, catalog)


def apply_catalog_profile(model: BaseChatModel, catalog: Mapping[str, Any]) -> BaseChatModel:
    profile: ModelProfile = {**(model.profile or {})}
    if isinstance(vision := catalog.get("supports_vision"), bool):
        profile["image_inputs"] = vision
    if isinstance(tools := catalog.get("supports_function_calling"), bool):
        profile["tool_calling"] = tools
    if profile:
        model.profile = profile
    return model
