"""빈 응답 재시도 미들웨어 + 기본 신뢰성 미들웨어 조립 (BE-S10 분리)."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Any, cast

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain.agents.structured_output import ToolStrategy
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage

from app.agent_runtime.runtime.model_refusal import (
    ProviderRefusalMiddleware,
    RefusalAwareFallbackMiddleware,
    RefusalNoticeMiddleware,
    refusal_in_message,
    resending_refused_request,
)
from app.agent_runtime.runtime.model_response_content import (
    OutputLimitError,
    hit_output_limit,
    skipped_tool,
    with_instruction,
)
from app.agent_runtime.runtime.model_response_content import (
    has_visible_ai_content as _has_visible_ai_content,
)
from app.agent_runtime.runtime.models import _is_retryable_model_error
from app.agent_runtime.stream_retry_policy import stop_delegation_retry
from app.llm_gateway.attempts import Limits
from app.llm_gateway.middleware import RouteFallbackMiddleware


def _empty_result(response: Any) -> Any:
    """Do not commit a blank turn or a cut tool call when the output budget ran out.

    A subagent may have run tools before this, so its parent must not repeat the delegation.
    """
    for message in getattr(response, "result", [response]):
        if hit_output_limit(message):
            error = OutputLimitError()
            stop_delegation_retry(error)
            raise error
    return response


def _refused(response: Any) -> bool:
    """A subagent has no ``ProviderRefusalMiddleware``, so its refusal arrives as an answer."""
    messages = getattr(response, "result", [response])
    return any(isinstance(m, AIMessage) and refusal_in_message(m) for m in messages)


def _output_tool_skipped(request: ModelRequest, response: Any) -> str | None:
    """What to add to the request when a run with an output format got its answer as text."""
    output = getattr(request, "response_format", None)
    if not isinstance(output, ToolStrategy) or not skipped_tool(response):
        return None
    names = " or ".join(spec.name for spec in output.schema_specs)
    return f"Answer with a tool call. Give the final answer only by calling {names}, not as text."


class EmptyContentRetryMiddleware(AgentMiddleware):
    """Ask again when an answer cannot be used: it is empty, its tool call was cut at the
    output limit, or it is text although the run's output format needs a tool call. A request
    that the provider refused is not sent again.
    """

    def __init__(self, *, max_retries: int = 1) -> None:
        super().__init__()
        self.max_retries = max(0, max_retries)
        self.tools = []

    def wrap_model_call(self, request: ModelRequest, handler: Any) -> Any:
        response = None
        for _ in range(self.max_retries + 1):
            response = handler(request)
            if _refused(response):
                return response
            if instruction := _output_tool_skipped(request, response):
                request = with_instruction(request, instruction)
            elif _has_visible_ai_content(response):
                return response
        return _empty_result(response)

    async def awrap_model_call(self, request: ModelRequest, handler: Any) -> Any:
        observe = getattr(request.model, "observe_stream_retry_budget", None)
        scope = cast(AbstractContextManager[Any], observe()) if callable(observe) else nullcontext()
        with scope as observation:
            response = None
            for _ in range(self.max_retries + 1):
                response = await handler(request)
                if _refused(response):
                    return response
                if instruction := _output_tool_skipped(request, response):
                    request = with_instruction(request, instruction)
                elif _has_visible_ai_content(response):
                    return response
                if resending_refused_request.get() or (
                    observation is not None and observation.started
                ):
                    break
            return _empty_result(response)


def gateway_reliability(candidates: list[BaseChatModel], limits: Limits) -> list[AgentMiddleware]:
    return [
        RefusalNoticeMiddleware(),
        RouteFallbackMiddleware(candidates[1:], limits),
        EmptyContentRetryMiddleware(max_retries=0),
        ProviderRefusalMiddleware(),
    ]


def _build_default_reliability_middleware(
    model_candidates: list[BaseChatModel],
    *,
    configured_types: set[str],
    gateway_limits: Limits | None = None,
) -> list[Any]:
    if gateway_limits is not None:
        return gateway_reliability(model_candidates, gateway_limits)

    from app.agent_runtime.runtime.studio_retry import StudioAwareRetry

    middleware: list[Any] = [RefusalNoticeMiddleware()]
    if len(model_candidates) > 1:
        middleware.append(RefusalAwareFallbackMiddleware(*model_candidates[1:]))
    if "model_retry" not in configured_types:
        middleware.append(
            StudioAwareRetry(
                max_retries=2,
                retry_on=_is_retryable_model_error,
                on_failure="error",
                initial_delay=1.0,
                backoff_factor=2.0,
                max_delay=60.0,
                jitter=True,
            )
        )
    middleware.append(EmptyContentRetryMiddleware(max_retries=1))
    middleware.append(ProviderRefusalMiddleware())
    return middleware
