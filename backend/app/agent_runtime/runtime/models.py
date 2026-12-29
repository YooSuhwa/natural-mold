"""Build validated chat and middleware routes for the current run."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from langchain_core.language_models import BaseChatModel

from app.agent_runtime.model_client_cache import moderation_clients
from app.agent_runtime.runtime.gateway_chat import (
    MiddlewareModelCredentialRequiredError,
    _candidate_key,
    _model_chain,
    build_candidate,
)
from app.agent_runtime.runtime.middleware_catalog import MODEL_FIELDS as _MIDDLEWARE_MODEL_FIELDS
from app.agent_runtime.runtime.middleware_catalog import has_middleware_reference
from app.agent_runtime.runtime_config import AgentConfig
from app.exceptions import AppError

if TYPE_CHECKING:
    from app.agent_runtime.room_auxiliary_models import RoomAuxiliaryModels

logger = logging.getLogger(__name__)


class OpenAIModerationModelRequiredError(AppError):
    """Raised when OpenAI moderation is configured on an agent that does not use OpenAI."""

    def __init__(self) -> None:
        super().__init__(
            code="openai_moderation_requires_openai_model",
            message=(
                "OpenAI 콘텐츠 모더레이션은 OpenAI 모델을 쓰는 에이전트에서만 실행됩니다. "
                "미들웨어를 제거하거나 에이전트 모델을 OpenAI 모델로 바꿔 주세요."
            ),
            status=422,
        )


def _require_middleware_model_key(provider: str, keys: dict[str, str | None]) -> str:
    api_key = keys.get(provider)
    if not api_key:
        raise MiddlewareModelCredentialRequiredError(provider)
    return api_key


def _middleware_chat_key(
    provider: str, keys: dict[str, str | None], cfg: AgentConfig | None = None
) -> str:
    api_key = keys.get(provider)
    if api_key == "" and cfg is not None and has_middleware_reference(cfg, provider):
        return ""
    return _require_middleware_model_key(provider, keys)


def _moderation_api_key(cfg: AgentConfig) -> str:
    from app.agent_runtime.middleware_registry import run_blocker

    if run_blocker("openai_moderation", cfg.provider) == "fails":
        raise OpenAIModerationModelRequiredError
    return _require_middleware_model_key("openai", cfg.provider_api_keys or {})


def validate_middleware_model_routes(cfg: AgentConfig) -> None:
    """Check stored model routes before accepting chat work, without building clients."""
    from app.agent_runtime.middleware_registry import (
        DEEPAGENT_BUILTIN_TYPES,
        middleware_model_providers,
        never_runs,
    )

    keys = {cfg.provider: (cfg.provider_api_keys or {}).get(cfg.provider)}
    for config in cfg.middleware_configs or ():
        kind = str(config.get("type"))
        if kind in DEEPAGENT_BUILTIN_TYPES or never_runs(kind):
            continue
        if kind == "openai_moderation":
            _moderation_api_key(cfg)
        for provider in middleware_model_providers(kind, config.get("params")):
            _middleware_chat_key(provider, keys, cfg)


def _resolve_middleware_model_params(
    configs: list[dict[str, Any]],
    provider_api_keys: dict[str, str | None],
    *,
    base_urls: dict[str, str | None] | None = None,
    room_models: RoomAuxiliaryModels | None = None,
    cfg: AgentConfig | None = None,
    catalog: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """미들웨어 config의 model 문자열을 BaseChatModel 객체로 사전 해석.

    User-facing agent runtime must not fall through to env/system credentials.
    The caller provides only user-owned provider keys; missing keys become a
    clear 422 error before LangChain model construction.

    ``base_urls`` names the endpoint each of those keys belongs to (the agent's own
    model route). A key goes only there, the rule ``same_route`` applies to fallback
    models: without it a gateway's key would reach the provider's default endpoint.
    """
    from app.agent_runtime.middleware_registry import never_runs

    resolved = []
    for config in configs:
        if never_runs(str(config.get("type"))):
            resolved.append(config)
            continue
        params = dict(config.get("params", {}))
        for field_name in _MIDDLEWARE_MODEL_FIELDS:
            val = params.get(field_name)
            if isinstance(val, str) and ":" in val:
                prov, mname = val.split(":", 1)
                api_key = _middleware_chat_key(prov, provider_api_keys, cfg)
                route: dict[str, Any] = {}
                if base_url := (base_urls or {}).get(prov):
                    route["base_url"] = base_url
                if cfg is None:
                    raise ValueError("middleware_model_requires_run")
                if (entry := (catalog or {}).get(val)) and (
                    room_models is None or str(room_models.routes[val][0]) == entry["model_id"]
                ):
                    route.update(entry)
                model = build_candidate(
                    cfg,
                    {"provider": prov, "model_name": mname, **route},
                    api_key,
                    primary=(prov, mname) == (cfg.provider, cfg.model_name),
                    purpose="middleware",
                    room_models=room_models,
                )
                params[field_name] = model if room_models is None else room_models.bind(val, model)
        resolved.append({**config, "params": params})
    return resolved


def _with_moderation_clients(
    configs: list[dict[str, Any]],
    cfg: AgentConfig,
    *,
    room_models: RoomAuxiliaryModels | None = None,
) -> list[dict[str, Any]]:
    """Give ``openai_moderation`` clients on the agent's own OpenAI route.

    Left alone, the middleware builds ``OpenAI()`` from the process environment, which
    skips the agent's credential, its base URL and the outbound client. Only an agent on an
    OpenAI model has that route (a run carries its own model provider's key and nothing
    else), so any other agent is told to remove the middleware or switch models.
    """
    if not any(config.get("type") == "openai_moderation" for config in configs):
        return configs
    from app.agent_runtime.model_provider_registry import _OPENAI_FAMILY_BASE_URLS
    from app.agent_runtime.room_auxiliary_models import moderation_model_name
    from app.llm_gateway.moderation import Moderation

    api_key = _moderation_api_key(cfg)
    base_url = cfg.base_url or _OPENAI_FAMILY_BASE_URLS["openai"]
    client, async_client = moderation_clients(api_key, base_url)
    resolved = []
    for config in configs:
        if config.get("type") == "openai_moderation":
            params = dict(config.get("params", {}))
            name = moderation_model_name(params)
            if room_models is None:
                active_clients = (client, async_client)
                config = {
                    **config,
                    "_moderation": Moderation.for_agent(cfg, model_name=name, base_url=base_url),
                }
            else:
                from app.agent_runtime.room_moderation import room_moderation_clients

                model_id, route = room_models.routes[f"openai:{name}"]
                active_clients = room_moderation_clients(
                    client,
                    async_client,
                    room_models.guard,
                    model_id=model_id,
                    route=route,
                    model_name=name,
                    meter=Moderation.for_agent(
                        cfg, model_name=name, base_url=base_url, model_id=model_id
                    ),
                )
            params.update(client=active_clients[0], async_client=active_clients[1])
            config = {**config, "params": params}
        resolved.append(config)
    return resolved


def _model_constructor_params(cfg: AgentConfig) -> dict[str, Any]:
    params = dict(cfg.model_params or {})
    params.pop("recursion_limit", None)
    params.pop("_moldy_single_send", None)
    if cfg.context_window:
        params["context_window"] = cfg.context_window
    return params


PROVIDER_TAG = "moldy_model_provider"


def _build_model_candidates(cfg: AgentConfig) -> list[BaseChatModel]:
    """Construct only authorized routes, in the order the caller resolved them."""
    from app.llm_gateway.credentials import scripted_chat
    from app.llm_gateway.errors import can_fallback_on_setup

    last_error: BaseException | None = None
    candidates: list[BaseChatModel] = []
    params = _model_constructor_params(cfg)
    chain = _model_chain(cfg)

    for idx, entry in enumerate(chain):
        try:
            if entry["provider"] == "e2e_scripted":
                model = scripted_chat(entry["provider"], entry["model_name"], **params)
            else:
                key = _candidate_key(cfg, entry)
                if key is None:
                    raise MiddlewareModelCredentialRequiredError(entry["provider"])
                model = build_candidate(cfg, entry, key, primary=idx == 0, params=params)
            if isinstance(model, BaseChatModel):
                model = model.model_copy(
                    update={"metadata": {**(model.metadata or {}), PROVIDER_TAG: entry["provider"]}}
                )
                object.__setattr__(model, "_moldy_candidate_index", idx)
                object.__setattr__(model, "_moldy_refusal_endpoint", entry.get("base_url"))
            candidates.append(model)
        except Exception as exc:
            last_error = exc
            if not candidates:
                if idx == len(chain) - 1 or not can_fallback_on_setup(exc):
                    raise
                logger.info(
                    "model %s/%s failed; trying fallback (%d remaining)",
                    entry["provider"],
                    entry["model_name"],
                    len(chain) - idx - 1,
                )
                continue
            logger.warning(
                "fallback model %s/%s could not be constructed; runtime fallback will skip it",
                entry["provider"],
                entry["model_name"],
                exc_info=True,
            )

    if candidates:
        return candidates
    assert last_error is not None  # noqa: S101 — loop invariant (type narrowing)
    raise last_error


def single_send_candidate(cfg: AgentConfig, candidate: BaseChatModel) -> BaseChatModel:
    """Use the identical configured route with provider SDK retries disabled."""

    index = getattr(candidate, "_moldy_candidate_index", None)
    if not isinstance(index, int):
        raise ValueError("Unknown refusal retry model")
    entry = _model_chain(cfg)[index]
    if entry["provider"] == "e2e_scripted":
        return candidate
    params = _model_constructor_params(cfg)
    key = _candidate_key(cfg, entry)
    if key is None:
        raise MiddlewareModelCredentialRequiredError(entry["provider"])
    model = build_candidate(
        cfg, entry, key, primary=index == 0, purpose="chat_refusal_retry", params=params
    )
    if cfg.room_execution is not None:
        from app.agent_runtime.room_call_guard import RoomCallGuard, room_candidate

        guard = RoomCallGuard.for_config(cfg)
        assert guard is not None  # noqa: S101 - room execution was checked above
        return room_candidate(guard, cfg, model, index=index)
    return model


def _build_model_with_fallback(cfg: AgentConfig) -> BaseChatModel:
    """Backward-compatible helper that returns the first constructible candidate."""

    return _build_model_candidates(cfg)[0]


def _is_retryable_model_error(exc: Exception) -> bool:
    """Compatibility predicate for the public runtime facade."""
    from app.agent_runtime.middleware_registry import retryable_model_error

    return retryable_model_error(exc)
