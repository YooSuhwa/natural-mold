"""Observe an interrupted stream and carry a stored model-attempt limit."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from json import JSONDecodeError
from typing import Any

import anthropic
import openai
from aiohttp import ClientError
from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables.config import (
    ensure_config,
    merge_configs,
    var_child_runnable_config,
)

from app.agent_runtime.lease_provider_retry_policy import is_retryable_provider_error
from app.agent_runtime.runtime.model_refusal import (
    classify_refusal,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.stream_retry_policy import (
    PartialModelStreamError,
    room_dispatch_denied,
    stop_delegation_retry,
    stream_retry_enabled,
)

_PROVIDER_ERRORS = (openai.APIError, anthropic.APIError, ClientError, JSONDecodeError)


class _ContentBoundary(BaseCallbackHandler):
    """Ignore the opening frame, which carries no answer, reasoning or tool call."""

    run_inline = True

    def __init__(self) -> None:
        self.started = False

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


def tracks_recovery_budget(cfg: AgentConfig) -> bool:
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
