"""Ask the next route when one route has given up.

A model that was given tools holds them in its provider's own form. A change of provider has to
start from the request before that, so it lives here and not in the model object.
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain.agents.middleware.model_fallback import _sanitize_request_for_fallback
from langchain_core.language_models import BaseChatModel

from .attempts import SWITCHABLE, Limits
from .contracts import LLMErrorKind, LogicalCall
from .errors import classify
from .guard import LOGICAL_CALL


def _window(model: Any) -> int:
    return (getattr(model, "profile", None) or {}).get("max_input_tokens") or 0


async def invoke_with_fallback[T](
    primary: BaseChatModel,
    fallbacks: Sequence[BaseChatModel],
    send: Callable[[BaseChatModel], Awaitable[T]],
    *,
    limits: Limits = Limits(),
) -> T:
    """Share one send budget across routes, including calls outside an agent graph."""
    logical = LogicalCall()
    token = LOGICAL_CALL.set(logical)
    try:
        candidates = [primary, *fallbacks]
        index = 0
        while True:
            try:
                return await send(candidates[index])
            except Exception as error:
                kind = classify(error).kind
                if kind not in SWITCHABLE or logical.sends >= limits.total:
                    raise
                longest = _window(candidates[index])
                index += 1
                if kind is LLMErrorKind.CONTEXT:
                    while index < len(candidates) and _window(candidates[index]) <= longest:
                        index += 1
                if index >= len(candidates):
                    raise
    finally:
        LOGICAL_CALL.reset(token)


class RouteFallbackMiddleware(AgentMiddleware):
    def __init__(self, fallbacks: list[BaseChatModel], limits: Limits | None = None) -> None:
        super().__init__()
        self.fallbacks = tuple(fallbacks)
        self.limits = limits or Limits()

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        async def send(candidate: BaseChatModel) -> ModelResponse:
            if candidate is request.model:
                return await handler(request)
            clean = _sanitize_request_for_fallback(request, candidate)
            return await handler(clean.override(model=candidate))

        return await invoke_with_fallback(request.model, self.fallbacks, send, limits=self.limits)
