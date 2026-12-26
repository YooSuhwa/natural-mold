"""모델 후보/폴백/재시도 판정 — ``runtime_component_builder`` 에서 분리 (BE-S10).

Patch-contract: 테스트는 ``runtime_component_builder.create_chat_model`` 을
patch 한다. 이 모듈의 함수들은 ``create_chat_model`` 을 builder 모듈 경유
call-time import 로 조회해 그 patch 가 계속 유효하다 (BE-S8 recorder→facade
패턴). 직접 top-level import 로 바꾸면 patch 가 우회된다.
"""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Any

from langchain_core.language_models import BaseChatModel

from app.agent_runtime.fallback_credentials import same_route
from app.agent_runtime.model_client_cache import moderation_clients
from app.agent_runtime.runtime.direct_stream_retry import direct_stream_retry_for
from app.agent_runtime.runtime.gateway_chat import build_candidate, chat_enabled
from app.agent_runtime.runtime_config import AgentConfig
from app.exceptions import AppError

if TYPE_CHECKING:
    from app.agent_runtime.room_auxiliary_models import RoomAuxiliaryModels

logger = logging.getLogger(__name__)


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


_MIDDLEWARE_MODEL_FIELDS = frozenset({"model", "fallback_model"})


def _require_middleware_model_key(provider: str, keys: dict[str, str | None]) -> str:
    api_key = keys.get(provider)
    if not api_key:
        raise MiddlewareModelCredentialRequiredError(provider)
    return api_key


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
            _require_middleware_model_key(provider, keys)


def _resolve_middleware_model_params(
    configs: list[dict[str, Any]],
    provider_api_keys: dict[str, str | None],
    *,
    base_urls: dict[str, str | None] | None = None,
    room_models: RoomAuxiliaryModels | None = None,
    cfg: AgentConfig | None = None,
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
    from app.agent_runtime.runtime_component_builder import create_chat_model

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
                api_key = _require_middleware_model_key(prov, provider_api_keys)
                route: dict[str, Any] = {}
                if base_url := (base_urls or {}).get(prov):
                    route["base_url"] = base_url
                if room_models is not None:
                    route["_moldy_single_send"] = True
                if cfg is not None and chat_enabled(cfg, "middleware"):
                    model = build_candidate(
                        cfg,
                        {"provider": prov, "model_name": mname, **route},
                        api_key,
                        primary=(prov, mname) == (cfg.provider, cfg.model_name),
                        purpose="middleware",
                    )
                else:
                    model = create_chat_model(
                        prov,
                        mname,
                        api_key=api_key,
                        allow_env_fallback=False,
                        **route,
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
    from app.llm_gateway.credentials import gateway_enabled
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
                if gateway_enabled("moderation"):
                    config = {
                        **config,
                        "_moderation": Moderation.for_agent(
                            cfg, model_name=name, base_url=base_url
                        ),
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
                    )
                    if gateway_enabled("moderation")
                    else None,
                )
            params.update(client=active_clients[0], async_client=active_clients[1])
            config = {**config, "params": params}
        resolved.append(config)
    return resolved


def _model_constructor_params(cfg: AgentConfig) -> dict[str, Any]:
    params = dict(cfg.model_params or {})
    params.pop("recursion_limit", None)
    params.pop("_moldy_single_send", None)
    if cfg.room_execution is not None:
        params["allow_env_fallback"] = False
    if direct_stream_retry_for(cfg) or cfg.room_execution is not None:
        params["_moldy_single_send"] = True
    if cfg.context_window:
        params["context_window"] = cfg.context_window
    return params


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


PROVIDER_TAG = "moldy_model_provider"


def _candidate_key(cfg: AgentConfig, entry: dict[str, Any]) -> str | None:
    if "api_key" not in entry and same_route(cfg.provider, cfg.base_url, entry):
        return cfg.api_key
    value = entry.get("api_key")
    if isinstance(value, str) and value:
        return value
    raise MiddlewareModelCredentialRequiredError(entry["provider"])


def _build_model_candidates(cfg: AgentConfig) -> list[BaseChatModel]:
    """Construct the primary chat model, walking ``model_fallback_chain``
    when the primary raises a recoverable error.

    This mirrors :func:`app.agent_runtime.model_factory.create_chat_model_with_fallback`
    but operates on the pre-resolved chain in ``AgentConfig`` so the executor
    can stay synchronous and DB-free. The chain entries are resolved by the
    caller (chat_service / trigger_executor) which has the DB session.
    """

    from app.agent_runtime.model_factory import _is_fallback_recoverable
    from app.agent_runtime.runtime_component_builder import create_chat_model

    last_error: BaseException | None = None
    candidates: list[BaseChatModel] = []
    params = _model_constructor_params(cfg)
    chain = _model_chain(cfg)

    for idx, entry in enumerate(chain):
        try:
            key = _candidate_key(cfg, entry)
            if chat_enabled(cfg):
                if not key:
                    raise MiddlewareModelCredentialRequiredError(entry["provider"])
                model = build_candidate(cfg, entry, key, primary=idx == 0, params=params)
            else:
                model = create_chat_model(
                    entry["provider"], entry["model_name"], key, entry.get("base_url"), **params
                )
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
                if idx == len(chain) - 1 or not _is_fallback_recoverable(exc):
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
    from app.agent_runtime.runtime_component_builder import create_chat_model

    index = getattr(candidate, "_moldy_candidate_index", None)
    if not isinstance(index, int):
        raise ValueError("Unknown refusal retry model")
    entry = _model_chain(cfg)[index]
    params = {**_model_constructor_params(cfg), "_moldy_single_send": True}
    key = _candidate_key(cfg, entry)
    if chat_enabled(cfg, "chat_refusal_retry"):
        if not key:
            raise MiddlewareModelCredentialRequiredError(entry["provider"])
        return build_candidate(
            cfg, entry, key, primary=index == 0, purpose="chat_refusal_retry", params=params
        )
    model = create_chat_model(
        entry["provider"],
        entry["model_name"],
        key,
        entry.get("base_url"),
        **params,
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
    from app.agent_runtime.model_factory import _is_fallback_recoverable
    from app.agent_runtime.run_error_codes import model_login_required
    from app.agent_runtime.runtime.model_refusal import classify_refusal, resending_refused_request
    from app.agent_runtime.stream_retry_policy import room_dispatch_denied

    if (
        room_dispatch_denied(exc)
        or model_login_required(exc)
        or resending_refused_request.get()
        or classify_refusal(exc) is not None
    ):
        return False
    if _is_fallback_recoverable(exc):
        return True
    return isinstance(exc, ValueError) and "No generations found in stream" in str(exc)
