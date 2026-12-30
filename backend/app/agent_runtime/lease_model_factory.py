"""Lease model factory: new, lease-owned, single-send chat models (internal I12).

Unlike :func:`app.agent_runtime.model_factory.create_chat_model`, nothing here
reads or writes the shared model cache: every call constructs a brand-new
model plus brand-new HTTP clients that only this lease owns and closes.
Supported providers are the OpenAI family (``openai``/``custom``/
``openrouter``/``openai_compatible``), ``anthropic`` and ``google``; anything
else, and any caller client/transport/retry override, is rejected before the
materialization marker with ``provider_transport_not_single_send``.

Every provider gets its canonical base URL pinned explicitly when the spec
names none (OpenAI family via ``_apply_openai_compatible_base_url``; ``custom``
has no canonical endpoint and must name one), and the pin is verified after
construction, so ``OPENAI_API_BASE``/``OPENAI_BASE_URL``/``ANTHROPIC_BASE_URL``/
``ANTHROPIC_API_URL``/``LANGSMITH_GATEWAY``/``GOOGLE_GEMINI_BASE_URL`` cannot
redirect a lease send.
If construction fails after the owned clients exist, they are closed before
the error propagates. A Pydantic ``ValidationError`` raised by a provider
constructor is re-raised as :class:`LeaseModelConstructionError` (still a
``ValueError``, like the original) naming only the rejected field locations:
its text and ``input_value`` (which may echo the API key) never reach logs or
run error messages (I24 L1).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models import BaseChatModel
from pydantic import ValidationError

from app.agent_runtime.lease_bound_model import (
    LeaseProviderTransportError,
    LeaseSendGuard,
    reject_transport_overrides,
)
from app.agent_runtime.lease_google_chat_model import LeaseGoogleChatModel
from app.agent_runtime.lease_google_transport import (
    GOOGLE_ADAPTER_MAX_RETRIES,
    GOOGLE_CANONICAL_BASE_URL,
    ProviderTransportDescriptor,
    new_google_transport_bundle,
    pending_google_transport,
    redact_base_url,
)
from app.agent_runtime.lease_owned_model_client import (
    ANTHROPIC_CANONICAL_BASE_URL,
    OwnedHttpClients,
    build_anthropic_model,
    build_openai_family_model,
    close_unused_owned,
)
from app.agent_runtime.model_provider_builders import (
    _apply_context_window_profile,
    _apply_gateway_endpoint,
    _apply_gpt5_quirks,
    _apply_openai_compatible_base_url,
    _apply_reasoning_support,
    _apply_sampling_support,
)
from app.agent_runtime.model_provider_registry import (
    _GPT5_DEFAULT_COMPLETION_TOKENS,
    idle_timeout_options,
)
from app.agent_runtime.openai_prompt_cache import prompt_cache_options, stored_answer_options
from app.agent_runtime.runtime.model_refusal import RefusalRetry, ResendObserver
from app.llm_gateway.attempts import Limits
from app.llm_gateway.contracts import Route

OPENAI_FAMILY = frozenset({"openai", "custom", "openrouter", "openai_compatible"})
SUPPORTED_PROVIDERS = OPENAI_FAMILY | {"anthropic", "google"}
_SCALAR_PARAMS = ("temperature", "top_p", "max_tokens")
_ALLOWED_PARAMS = frozenset(
    {*_SCALAR_PARAMS, "context_window", "use_responses_api", "prompt_cache_key", "reasoning_effort"}
)


@dataclass(frozen=True, slots=True)
class PreparedModel:
    """Authorized route data frozen before any provider client is constructed."""

    route: Route
    purpose: str
    limits: Limits
    catalog: Mapping[str, Any]
    credential_version: str | None
    fallbacks: tuple[LeaseModelSpec, ...] = ()
    refusal: RefusalRetry = RefusalRetry()
    on_resend: ResendObserver | None = field(default=None, repr=False, compare=False)


@dataclass(frozen=True, slots=True)
class LeaseModelSpec:
    """Factory-owned inputs for one lease model; carries no client or transport."""

    provider: str
    model_name: str
    api_key: str = field(repr=False)
    base_url: str | None = None
    params: Mapping[str, Any] = field(default_factory=dict)
    gateway: PreparedModel | None = field(default=None, repr=False, kw_only=True)


@dataclass(eq=False, slots=True)
class LeaseOwnedModel:
    """One lease-owned model, its frozen transport facts, and its cleanup owner."""

    model: BaseChatModel
    transport: ProviderTransportDescriptor
    _cleanup: Any = field(repr=False)

    async def aclose(self) -> None:
        """Close each owned client side exactly once; never a shared client."""

        await self._cleanup.aclose()


def _base_kwargs(spec: LeaseModelSpec) -> tuple[dict[str, Any], int | None]:
    if spec.provider not in SUPPORTED_PROVIDERS:
        raise LeaseProviderTransportError(f"unsupported lease provider {spec.provider!r}")
    if not spec.api_key:
        raise LeaseProviderTransportError("lease models require a resolved api key")
    reject_transport_overrides(spec.params, where="lease model params")
    unknown = sorted(set(spec.params) - _ALLOWED_PARAMS)
    if unknown:
        raise LeaseProviderTransportError(f"unsupported lease model params {unknown}")
    kwargs: dict[str, Any] = {
        "model": spec.model_name,
        "api_key": spec.api_key,
        **idle_timeout_options(spec.provider),
    }
    if spec.base_url:
        kwargs["base_url"] = spec.base_url
    for name in _SCALAR_PARAMS:
        value = spec.params.get(name)
        if value is None or (name == "top_p" and value == 1.0):
            continue
        kwargs[name] = value
    _apply_sampling_support(spec.provider, spec.model_name, kwargs)
    _apply_reasoning_support(
        spec.provider, spec.model_name, kwargs, spec.params.get("reasoning_effort")
    )
    if spec.params.get("use_responses_api") is not None:
        if spec.provider not in OPENAI_FAMILY:
            raise LeaseProviderTransportError("use_responses_api is OpenAI-family only")
        kwargs["use_responses_api"] = bool(spec.params["use_responses_api"])
    window = spec.params.get("context_window")
    return kwargs, window if isinstance(window, int) and window > 0 else None


def _descriptor(spec: LeaseModelSpec, model: Any, owned: OwnedHttpClients, base: str | None):
    return ProviderTransportDescriptor(
        provider=spec.provider,
        transport_kind="httpx_async",
        client_identity=id(owned.async_client),
        sdk_attempts=1,
        adapter_max_retries=int(model.max_retries),
        base_url=redact_base_url(base),
        api_version=None,
        allowed_headers=(),
        cleanup_owner="lease_owned_http_clients",
    )


class LeaseModelConstructionError(ValueError):
    """Scrubbed provider-constructor validation failure (no input values)."""

    code = "lease_model_construction_invalid"


def _scrubbed(error: ValidationError) -> LeaseModelConstructionError:
    locations = sorted(
        {".".join(str(part) for part in item["loc"]) for item in error.errors(include_input=False)}
    )
    return LeaseModelConstructionError(f"{LeaseModelConstructionError.code}: {locations}")


def create_lease_chat_model(spec: LeaseModelSpec, *, guard: LeaseSendGuard) -> LeaseOwnedModel:
    """Construct a new lease-owned model; the caller owns ``aclose()``."""

    try:
        return _create(spec, guard)
    except ValidationError as error:
        raise _scrubbed(error) from None


def _create(spec: LeaseModelSpec, guard: LeaseSendGuard) -> LeaseOwnedModel:
    kwargs, window = _base_kwargs(spec)
    if spec.provider == "google":
        bundle = new_google_transport_bundle()
        kwargs.setdefault("base_url", GOOGLE_CANONICAL_BASE_URL)
        kwargs.update(max_retries=GOOGLE_ADAPTER_MAX_RETRIES, vertexai=False)
        try:
            with pending_google_transport(bundle):
                google = LeaseGoogleChatModel(**kwargs)
            google.bind_lease_guard(guard, provider=spec.provider)
        except BaseException:
            close_unused_owned(bundle.cleanup.aclose)
            raise
        _apply_context_window_profile(google, window)
        return LeaseOwnedModel(google, google.lease_transport, bundle.cleanup)

    owned = OwnedHttpClients.fresh()
    try:
        model, base = _build_http_model(spec, kwargs, guard, owned)
    except BaseException:
        close_unused_owned(owned.aclose)
        raise
    _apply_context_window_profile(model, window)
    return LeaseOwnedModel(model, _descriptor(spec, model, owned, base), owned)


def _build_http_model(
    spec: LeaseModelSpec, kwargs: dict[str, Any], guard: LeaseSendGuard, owned: OwnedHttpClients
) -> tuple[Any, str | None]:
    if spec.provider == "anthropic":
        kwargs.setdefault("base_url", ANTHROPIC_CANONICAL_BASE_URL)
        model = build_anthropic_model(kwargs, guard=guard, owned=owned)
        return model, model.anthropic_api_url
    _apply_gpt5_quirks(
        spec.provider,
        spec.model_name,
        kwargs,
        completion_token_default=_GPT5_DEFAULT_COMPLETION_TOKENS,
    )
    _apply_openai_compatible_base_url(spec.provider, kwargs)
    _apply_gateway_endpoint(spec.provider, spec.model_name, kwargs)
    kwargs.update(
        prompt_cache_options(
            spec.provider, kwargs.get("base_url"), spec.params.get("prompt_cache_key")
        )
    )
    kwargs.update(stored_answer_options(spec.provider, kwargs.get("base_url")))
    model = build_openai_family_model(
        {**kwargs, "stream_usage": True}, guard=guard, owned=owned, provider=spec.provider
    )
    return model, model.openai_api_base
