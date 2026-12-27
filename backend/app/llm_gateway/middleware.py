"""Switch routes before provider-specific tool and cache formatting, never after output."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Sequence

from langchain.agents.middleware import AgentMiddleware, ModelRequest, ModelResponse
from langchain.agents.middleware.model_fallback import _sanitize_request_for_fallback
from langchain_core.language_models import BaseChatModel
from langchain_core.messages.utils import count_tokens_approximately

from app.agent_runtime.runtime.model_refusal import (
    RefusalRetry,
    ResendObserver,
    provider_of,
    resending_refused_request,
)
from app.agent_runtime.stream_retry_authority import model_attempt_scope
from app.agent_runtime.stream_retry_policy import stop_delegation_retry
from app.tool_gateway.catalog import sent_tools

from .attempts import SWITCHABLE, Limits
from .capabilities import requires_vision, supports_request
from .contracts import LLMErrorKind, LogicalCall
from .errors import classify
from .guard import LOGICAL_CALL, GatewayGuard
from .health import ACTIVE_SELECTION, Selection, unavailable


def _window(model: BaseChatModel) -> int:
    return (model.profile or {}).get("max_input_tokens") or 0


def _compatible(request: ModelRequest, fallbacks: Sequence[BaseChatModel]) -> list[BaseChatModel]:
    if not fallbacks:
        return []
    messages = [*request.messages]
    if request.system_message is not None:
        messages.insert(0, request.system_message)
    needs_vision = requires_vision(messages)
    tokens = count_tokens_approximately(
        messages, tools=sent_tools(request), chars_per_token=2, tokens_per_image=1600
    )
    compatible = []
    for model in fallbacks:
        profile = model.profile or {}
        if supports_request(
            supports_vision=profile.get("image_inputs"),
            supports_function_calling=profile.get("tool_calling"),
            context_window=profile.get("max_input_tokens"),
            needs_vision=needs_vision,
            needs_tools=bool(request.tools),
            input_tokens=tokens,
        ):
            compatible.append(model)
    return compatible


async def _select(
    candidates: Sequence[BaseChatModel], start: int, *, force: bool
) -> tuple[int, GatewayGuard | None, Selection] | None:
    guards = []
    for model in candidates[start:]:
        guard = getattr(model, "_lease_guard", None)
        if not isinstance(guard, GatewayGuard) or guard.health is None:
            break
        guards.append(guard)
    if guards:
        health = guards[0].health
        if health is not None:
            choice = await health.select(
                [item.route for item in guards],
                force=force and start + len(guards) == len(candidates),
            )
            if choice is not None:
                return start + choice.index, guards[choice.index], choice
    first_plain = start + len(guards)
    if first_plain >= len(candidates):
        return None
    return first_plain, None, Selection(0)


async def invoke_with_fallback[T](
    primary: BaseChatModel,
    fallbacks: Sequence[BaseChatModel],
    send: Callable[[BaseChatModel], Awaitable[T]],
    *,
    limits: Limits = Limits(),
    on_refusal: Callable[[BaseChatModel, Sequence[BaseChatModel], Exception], Awaitable[T]]
    | None = None,
) -> T:
    """Share one send budget across routes, including calls outside an agent graph."""
    logical = LogicalCall()
    token = LOGICAL_CALL.set(logical)
    try:
        candidates = [primary, *fallbacks]
        selected = await _select(candidates, 0, force=True)
        if selected is None:
            raise unavailable()
        while True:
            logical.balance_notice = None
            before_send = logical.sends
            index, guard, selection = selected
            active = ACTIVE_SELECTION.set((guard.route, selection) if guard else None)
            try:
                return await send(candidates[index])
            except Exception as error:
                if (
                    selection.forced
                    or logical.sends == before_send
                    or logical.stopped
                    or logical.sends >= limits.total
                ):
                    raise
                retry = logical.stream_retry
                failure = (
                    retry.failure if retry is not None and retry.error is error else classify(error)
                )
                kind = failure.kind
                if kind is LLMErrorKind.REFUSAL and on_refusal is not None:
                    return await on_refusal(candidates[index], candidates[index + 1 :], error)
                if kind not in SWITCHABLE or (
                    kind is LLMErrorKind.BAD_REQUEST and failure.status is None
                ):
                    raise
                if kind is LLMErrorKind.CONTEXT:
                    window = _window(candidates[index])
                    candidates[index + 1 :] = [
                        model for model in candidates[index + 1 :] if _window(model) > window
                    ]
                eligible = [
                    i
                    for i in range(index + 1, len(candidates))
                    if retry is None or retry.accepts(candidates[i])
                ]
                next_choice = await _select([candidates[i] for i in eligible], 0, force=False)
                if next_choice is None:
                    raise
                relative_index, next_guard, next_selection = next_choice
                selected = eligible[relative_index], next_guard, next_selection
            finally:
                ACTIVE_SELECTION.reset(active)
    except Exception:
        if logical.balance_notice is not None:
            await logical.balance_notice.deliver()
        raise
    finally:
        LOGICAL_CALL.reset(token)


class RouteFallbackMiddleware(AgentMiddleware):
    def __init__(self, fallbacks: list[BaseChatModel], limits: Limits | None = None) -> None:
        super().__init__()
        self.fallbacks = tuple(fallbacks)
        self.limits = limits or Limits()
        self.retry = RefusalRetry()
        self.on_resend: ResendObserver | None = None
        self.single_send_model: Callable[[BaseChatModel], BaseChatModel] | None = None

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

        async def refused(
            source: BaseChatModel, remaining: Sequence[BaseChatModel], error: Exception
        ) -> ModelResponse:
            for candidate in remaining:
                destination = provider_of(candidate)
                if not destination or not self.retry.allows(
                    provider_of(source),
                    destination,
                    source_url=getattr(source, "_moldy_refusal_endpoint", None),
                    destination_url=getattr(candidate, "_moldy_refusal_endpoint", None),
                ):
                    continue
                if self.single_send_model is None:
                    raise error
                once = self.single_send_model(candidate)
                chosen = await _select([once], 0, force=False)
                if chosen is None:
                    continue
                _, guard, selection = chosen
                if self.on_resend is not None:
                    await self.on_resend(provider_of(source), destination)
                token = resending_refused_request.set(True)
                active = ACTIVE_SELECTION.set((guard.route, selection) if guard else None)
                try:
                    return await send(once)
                finally:
                    ACTIVE_SELECTION.reset(active)
                    resending_refused_request.reset(token)
            raise error

        execution = getattr(request.runtime, "execution_info", None)
        with model_attempt_scope(execution, self.limits.per_route):
            try:
                return await invoke_with_fallback(
                    request.model,
                    _compatible(request, self.fallbacks),
                    send,
                    limits=self.limits,
                    on_refusal=refused,
                )
            except Exception as error:
                stop_delegation_retry(error)
                raise
