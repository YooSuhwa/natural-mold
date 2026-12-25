"""Bound opt-in direct provider sends to one budget per model call."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from json import JSONDecodeError
from typing import Any

import anthropic
import openai
from aiohttp import ClientError
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain.agents.middleware.model_fallback import _sanitize_request_for_fallback
from langchain_core.callbacks import BaseCallbackHandler, BaseCallbackManager
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage
from langchain_core.runnables.config import (
    ensure_config,
    merge_configs,
    var_child_runnable_config,
)

from app.agent_runtime.lease_provider_retry_policy import is_retryable_provider_error
from app.agent_runtime.runtime.model_refusal import (
    RefusalRetry,
    ResendObserver,
    classify_refusal,
    provider_of,
)
from app.agent_runtime.runtime.model_response_content import (
    OutputLimitError,
    has_visible_ai_content,
    hit_output_limit,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.stream_retry_authority import (
    StreamAttemptDenied,
    check_stream_attempt,
    model_attempt_scope,
)
from app.agent_runtime.stream_retry_policy import (
    AttemptOutcome,
    PartialModelStreamError,
    gateway_stream_status,
    record_stream_attempt,
    room_dispatch_denied,
    stop_delegation_retry,
    stream_error_retryable,
    stream_retry_enabled,
    verified_stream_origin,
)
from app.chat_gateway_origin import gateway_origin

_PROVIDER_ERRORS = (openai.APIError, anthropic.APIError, ClientError, JSONDecodeError)


class _OutputBoundary(BaseCallbackHandler):
    """Observe the first model output in either LangGraph streaming protocol."""

    run_inline = True

    def __init__(self) -> None:
        self.started = False

    def on_llm_new_token(self, token: str, **kwargs: Any) -> None:
        self.started = True

    def on_stream_event(self, event: Any, **kwargs: Any) -> None:
        self.started = True

    def attach(self, model: BaseChatModel) -> BaseChatModel:
        callbacks = model.callbacks
        if isinstance(callbacks, BaseCallbackManager):
            callbacks = callbacks.copy()
            callbacks.add_handler(self, inherit=False)
        else:
            callbacks = [*(callbacks or []), self]
        return model.model_copy(update={"callbacks": callbacks})


class _ContentBoundary(_OutputBoundary):
    """Ignore the opening frame, which carries no answer, reasoning or tool call."""

    def on_llm_new_token(self, token: str, **kwargs: Any) -> None:
        message = getattr(kwargs.get("chunk"), "message", None)
        self.started |= bool(token or getattr(message, "tool_call_chunks", None))

    def on_stream_event(self, event: Any, **kwargs: Any) -> None:
        self.started |= event["event"] not in {"message-start", "message-finish"}


class PartialStreamMiddleware(AgentMiddleware):
    """Report a provider stream that broke after output so that no retry sends it again.

    It has to run inside every retry and fallback middleware.
    """

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        boundary = _ContentBoundary()
        watched = merge_configs(ensure_config(), {"callbacks": [boundary]})
        token = var_child_runnable_config.set(watched)
        try:
            return await handler(request)
        except Exception as exc:
            if (
                boundary.started
                and (isinstance(exc, _PROVIDER_ERRORS) or is_retryable_provider_error(exc))
                and classify_refusal(exc) is None
                and not room_dispatch_denied(exc)
            ):
                partial = PartialModelStreamError()
                stop_delegation_retry(partial)
                raise partial from exc
            raise
        finally:
            var_child_runnable_config.reset(token)


def direct_stream_retry_for(cfg: AgentConfig) -> bool:
    if cfg.run_path not in {"chat", "subagent"}:
        return False
    return stream_retry_enabled(cfg.provider) or any(
        stream_retry_enabled(entry.get("provider", "")) for entry in cfg.model_fallback_chain or ()
    )


def configured_attempts(middleware_configs: list[dict[str, Any]] | None) -> int:
    for config in middleware_configs or ():
        if config.get("type") == "model_retry":
            limit = (config.get("params") or {}).get("max_retries", 2)
            if not isinstance(limit, int) or isinstance(limit, bool) or limit < 0:
                raise ValueError("model_retry max_retries must be a non-negative integer")
            return min(2, limit) + 1
    return 3


def _approved_direct_origin(model: BaseChatModel) -> str | None:
    provider = (model.metadata or {}).get("moldy_provider")
    if not isinstance(provider, str):
        return None
    sdk = getattr(model, "root_async_client", None)
    if sdk is None or getattr(getattr(model, "async_client", None), "_client", None) is not sdk:
        return None
    base = gateway_origin(getattr(sdk, "base_url", None))
    if base != getattr(model, "_moldy_stream_retry_origin", None):
        return None
    return verified_stream_origin(provider, base)


def _retryable_direct_error(model: BaseChatModel, exc: Exception) -> bool:
    provider = (model.metadata or {}).get("moldy_provider")
    return isinstance(provider, str) and stream_error_retryable(
        exc,
        is_retryable_provider_error,
        provider=provider,
        client_base_url=_approved_direct_origin(model),
    )


@dataclass(frozen=True)
class _GatewayResend:
    issuer: BaseChatModel
    error: Exception

    def verify(self, destination: BaseChatModel) -> None:
        if not _retryable_direct_error(self.issuer, self.error) or not _approved_direct_origin(
            destination
        ):
            raise self.error


class DirectStreamRetryMiddleware(AgentMiddleware):
    """Use one provider send per attempt, sharing the budget with fallbacks."""

    def __init__(
        self,
        *,
        fallbacks: list[BaseChatModel],
        max_attempts: int = 3,
        check_authority: Callable[[], Awaitable[None]] = check_stream_attempt,
        initial_delay: float = 1.0,
        refusal_retry: RefusalRetry | None = None,
        on_resend: ResendObserver | None = None,
    ) -> None:
        self.fallbacks = tuple(fallbacks)
        self.max_attempts = min(3, max(1, max_attempts))
        self.check_authority = check_authority
        self.initial_delay = initial_delay
        self.refusal_retry = refusal_retry or RefusalRetry()
        self.on_resend = on_resend

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | AIMessage:
        try:
            return await self._attempts(request, handler)
        except (Exception, asyncio.CancelledError) as exc:
            stop_delegation_retry(exc)
            raise

    async def _admit(
        self, number: int, gateway: _GatewayResend | None, destination: BaseChatModel
    ) -> None:
        if number == 1:
            await self.check_authority()
            return
        previous = number - 1
        try:
            await asyncio.sleep(self.initial_delay * 2 ** (previous - 1))
            if gateway is not None:
                gateway.verify(destination)
            await self.check_authority()
            if gateway is not None:
                gateway.verify(destination)
        except asyncio.CancelledError:
            record_stream_attempt(attempt=previous, output_started=False, outcome="cancelled")
            raise
        except Exception:
            record_stream_attempt(attempt=previous, output_started=False, outcome="denied")
            raise
        record_stream_attempt(attempt=previous, output_started=False, outcome="retry")

    async def _attempts(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        candidates = (request.model, *self.fallbacks)
        candidate_index = 0
        gateway: _GatewayResend | None = None
        policy_resend: tuple[str | None, str] | None = None
        for number in range(1, self.max_attempts + 1):
            candidate = candidates[candidate_index]
            attempt_request = (
                _sanitize_request_for_fallback(request, candidate) if candidate_index else request
            )
            with model_attempt_scope(
                getattr(request.runtime, "execution_info", None), self.max_attempts
            ):
                await self._admit(number, gateway, candidate)
            if policy_resend is not None and self.on_resend is not None:
                await self.on_resend(*policy_resend)
            boundary = _OutputBoundary()
            attempt_request = attempt_request.override(model=boundary.attach(candidate))
            try:
                response = await handler(attempt_request)
            except asyncio.CancelledError:
                record_stream_attempt(
                    attempt=number, output_started=boundary.started, outcome="cancelled"
                )
                raise
            except (StreamAttemptDenied, PartialModelStreamError):
                raise
            except Exception as exc:
                if room_dispatch_denied(exc):
                    raise
                outcome: AttemptOutcome
                if boundary.started:
                    outcome = "partial"
                elif policy_resend is not None or number >= self.max_attempts:
                    outcome = "exhausted"
                elif classify_refusal(exc) is not None:
                    source = provider_of(candidate)
                    for index in range(candidate_index + 1, len(candidates)):
                        destination = provider_of(candidates[index])
                        if destination and self.refusal_retry.allows(
                            source,
                            destination,
                            source_url=getattr(candidate, "_moldy_refusal_endpoint", None),
                            destination_url=getattr(
                                candidates[index], "_moldy_refusal_endpoint", None
                            ),
                        ):
                            candidate_index = index
                            policy_resend = source, destination
                            gateway = None
                            break
                    if policy_resend is not None:
                        continue
                    outcome = "unclassified"
                elif not _retryable_direct_error(candidate, exc):
                    outcome = "unclassified"
                else:
                    next_index = min(candidate_index + 1, len(candidates) - 1)
                    gateway = _GatewayResend(candidate, exc) if gateway_stream_status(exc) else None
                    if gateway is None or _approved_direct_origin(candidates[next_index]):
                        candidate_index = next_index
                    continue
                record_stream_attempt(
                    attempt=number, output_started=boundary.started, outcome=outcome
                )
                if outcome == "partial":
                    raise PartialModelStreamError() from exc
                raise
            if (
                number == 1
                and self.max_attempts > 1
                and not boundary.started
                and isinstance((candidate.metadata or {}).get("moldy_provider"), str)
                and not has_visible_ai_content(response)
            ):
                continue
            if not has_visible_ai_content(response) and any(
                map(hit_output_limit, getattr(response, "result", [response]))
            ):
                record_stream_attempt(
                    attempt=number, output_started=boundary.started, outcome="exhausted"
                )
                raise OutputLimitError
            record_stream_attempt(
                attempt=number, output_started=boundary.started, outcome="success"
            )
            return response
        raise AssertionError("a model call must return or propagate its last error")

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        return handler(request)
