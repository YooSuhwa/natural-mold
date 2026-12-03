"""A provider's policy refusal: recognize it, do not resend it, tell the user.

A refusal is the provider declining the request, not a fault. Sending the same request to
another model moves the refused content to a provider the company may not have chosen, so a
refusal is never retried and never falls through to a fallback model unless the company
allows it (``RefusalRetry``).

Three pieces, outermost first:

* ``RefusalNoticeMiddleware`` answers a final refusal with a notice instead of failing the
  run, and marks the refused inputs so later requests leave them out (``guardrails.history``).
* ``RefusalAwareFallbackMiddleware`` is the fallback chain that stops at a refusal.
* ``ProviderRefusalMiddleware`` turns a provider's "successful" filtered response into the
  same ``ModelRefusalError`` an explicit refusal block raises.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any, Literal, cast

from langchain.agents.middleware import AgentMiddleware, ModelFallbackMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.exceptions import ModelRefusalError
from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, AnyMessage, BaseMessage
from sqlalchemy import select

from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.stream_retry_policy import room_dispatch_denied
from app.guardrails.history import (
    BLOCKED_SLOTS,
    REFUSED_INPUTS,
    current_inputs,
    message_texts,
    model_copy,
    note_refused_input,
    text_digest,
)

logger = logging.getLogger(__name__)
RefusalRetryMode = Literal["off", "same_provider", "allowed_providers"]
MODEL_REFUSAL = "moldy_model_refusal"
RETRY_SETTING = "model_refusal_retry"  # ``tenants.settings`` key
RUN_ERROR_CODE = "model_refused"
_MAX_CHAIN = 8
# Finish reasons a provider reports on a response it filtered instead of answering.
_FILTERED_FINISH = frozenset(
    {"content_filter", "refusal", "safety", "prohibited_content", "blocklist", "spii"}
)
_UNSPECIFIED_BLOCK = frozenset({"", "0", "block_reason_unspecified", "blocked_reason_unspecified"})


@dataclass(frozen=True, slots=True)
class Refusal:
    kind: Literal["refusal", "content_filter"]
    category: str | None = None
    explanation: str | None = None


@dataclass(frozen=True, slots=True)
class RefusalRetry:
    """Whether a refused request may be sent once more, and to which providers."""

    mode: RefusalRetryMode = "off"
    providers: frozenset[str] = frozenset()

    def allows(
        self,
        refused_by: str | None,
        candidate: str | None,
        *,
        source_url: str | None = None,
        destination_url: str | None = None,
    ) -> bool:
        if candidate is None:
            return False
        if self.mode == "same_provider":
            return (
                refused_by is not None
                and candidate == refused_by
                and (source_url or "").rstrip("/") == (destination_url or "").rstrip("/")
            )
        if self.mode == "allowed_providers":
            return candidate in self.providers
        return False


def retry_from_settings(settings: Mapping[str, Any] | None) -> RefusalRetry:
    """The company's stored policy; anything absent or unreadable means ``off``."""
    stored = (settings or {}).get(RETRY_SETTING)
    if not isinstance(stored, Mapping):
        return RefusalRetry()
    mode = stored.get("mode")
    providers = stored.get("providers")
    if mode not in ("same_provider", "allowed_providers"):
        return RefusalRetry()
    names = [p for p in providers if isinstance(p, str)] if isinstance(providers, list) else []
    return RefusalRetry(mode, frozenset(names))


async def load_refusal_retry(cfg: AgentConfig) -> RefusalRetry:
    """The run's company policy; ``off`` when it cannot be read."""
    try:
        from app.agent_runtime.runtime.shared_memo import memory_session
        from app.models.organization import Tenant

        async with memory_session(None, cfg) as session:
            settings = await session.scalar(
                select(Tenant.settings).where(Tenant.id == cfg.org_context.tenant_id)
            )
        return retry_from_settings(settings)
    except Exception:  # noqa: BLE001 — without the answer a refusal is simply not resent
        logger.warning("model refusal retry policy load failed", exc_info=True)
        return RefusalRetry()


def provider_of(model: object) -> str | None:
    """The Moldy provider a candidate model was built for (``_build_model_candidates``)."""
    metadata = getattr(model, "metadata", None)
    provider = metadata.get("moldy_model_provider") if isinstance(metadata, dict) else None
    return provider if isinstance(provider, str) else None


def _text(value: object) -> str | None:
    return value.strip() or None if isinstance(value, str) else None


def refusal_in_message(message: BaseMessage) -> Refusal | None:
    """The refusal a response carries, whether as a standard block or provider metadata."""
    meta = message.response_metadata
    finish = meta.get("finish_reason") or meta.get("stop_reason")
    if isinstance(finish, str) and finish.lower() in _FILTERED_FINISH:
        kind = "refusal" if finish.lower() == "refusal" else "content_filter"
        return Refusal(kind, finish.lower())
    feedback = meta.get("prompt_feedback")
    reason = feedback.get("block_reason") if isinstance(feedback, dict) else None
    # The SDK reports an enum; only its member name says why (``BlockedReason.SAFETY``).
    name = str(getattr(reason, "name", reason)).rsplit(".", 1)[-1].lower()
    if reason is not None and name not in _UNSPECIFIED_BLOCK:
        return Refusal("content_filter", name)
    explicit = _text(message.additional_kwargs.get("refusal"))
    if explicit:
        return Refusal("refusal", explanation=explicit)
    # A partially streamed Anthropic tool block can lack fields required by the
    # content-block translator. Provider finish metadata above stays authoritative.
    if isinstance(message, AIMessage) and message.tool_calls:
        return None
    for block in message.content_blocks:
        if block["type"] == "refusal":
            extras = block.get("extras")
            category = extras.get("category") if isinstance(extras, dict) else None
            return Refusal("refusal", _text(category), _text(block.get("refusal")))
    return None


def _filtered_request(error: BaseException) -> Refusal | None:
    """A request the provider rejected with a content-filter error (HTTP 400)."""
    code = getattr(error, "code", None)
    body = getattr(error, "body", None)
    inner = body.get("innererror") if isinstance(body, dict) else None
    inner_code = inner.get("code") if isinstance(inner, dict) else None
    if code == "content_filter" or inner_code == "ResponsibleAIPolicyViolation":
        return Refusal("content_filter", _text(inner_code) or "content_filter")
    return None


def classify_refusal(error: BaseException | None) -> Refusal | None:
    """The policy refusal behind ``error`` or anything it was raised from, else ``None``."""
    seen: list[BaseException] = []
    while error is not None and len(seen) < _MAX_CHAIN and error not in seen:
        seen.append(error)
        if isinstance(error, ModelRefusalError):
            raw = error.raw_message
            return (raw is not None and refusal_in_message(raw)) or Refusal(
                "refusal", explanation=_text(str(error))
            )
        if (filtered := _filtered_request(error)) is not None:
            return filtered
        error = error.__cause__ or error.__context__
    return None


def refusal_notice(refusal: Refusal) -> str:
    detail = f" (분류: {refusal.category})" if refusal.category else ""
    return (
        f"모델의 안전 정책에 따라 이 요청에는 답변하지 않았습니다{detail}. "
        "같은 요청을 다시 보내도 결과가 달라지지 않을 수 있으니 요청 내용을 바꿔서 다시 "
        "시도해 주세요."
    )


class ProviderRefusalMiddleware(AgentMiddleware):
    """Raise ``ModelRefusalError`` for a response the provider filtered without an error."""

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        return raise_if_filtered(handler(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        return raise_if_filtered(await handler(request))


def raise_if_filtered[T](response: T) -> T:
    """Recognize a provider's refusal before its response metadata is projected."""
    result = getattr(getattr(response, "model_response", response), "result", None)
    for message in result if isinstance(result, list) else [response]:
        if not isinstance(message, AIMessage):
            continue
        if (refusal := refusal_in_message(message)) is not None:
            raise ModelRefusalError(
                f"Model refused to produce the requested output ({refusal.category})",
                raw_message=message,
            )
    return response


# Inner empty-response and transient retries share the single company-authorized resend.
resending_refused_request: ContextVar[bool] = ContextVar("resending_refused_request", default=False)
type ResendObserver = Callable[[str | None, str], Awaitable[None]]


class RefusalAwareFallbackMiddleware(ModelFallbackMiddleware):
    """The fallback chain, except that a refused request is not sent on to other models.

    ``providers`` names the provider of each fallback model in order. With the default policy
    no model is called after a refusal; with a company policy that allows it, the first
    permitted fallback is tried once.
    """

    def __init__(
        self,
        first_model: BaseChatModel,
        *additional_models: BaseChatModel,
        retry: RefusalRetry | None = None,
    ) -> None:
        super().__init__(first_model, *additional_models)
        self.retry = retry or RefusalRetry()
        self.on_resend: ResendObserver | None = None
        self.single_send_model: Callable[[BaseChatModel], BaseChatModel] | None = None

    def wrap_model_call(self, request: Any, handler: Any) -> Any:
        # Synchronous callers cannot establish an audited policy exception.
        refused: Exception | None = None

        def once(attempt: ModelRequest) -> Any:
            nonlocal refused
            if refused is not None:
                raise refused
            try:
                return handler(attempt)
            except Exception as exc:
                if classify_refusal(exc) is not None:
                    refused = exc
                raise

        return super().wrap_model_call(request, once)

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse | AIMessage:
        refused: list[tuple[Exception, BaseChatModel]] = []
        resent = False
        denial: Exception | None = None

        async def once(attempt: ModelRequest) -> ModelResponse:
            nonlocal resent, denial
            if denial is not None:
                raise denial
            if refused:
                error, refused_by = refused[0]
                candidate = provider_of(attempt.model)
                if (
                    resent
                    or candidate is None
                    or not self.retry.allows(
                        provider_of(refused_by),
                        candidate,
                        source_url=getattr(refused_by, "_moldy_refusal_endpoint", None),
                        destination_url=getattr(attempt.model, "_moldy_refusal_endpoint", None),
                    )
                ):
                    raise error
                resent = True
                if self.single_send_model is not None:
                    attempt = attempt.override(model=self.single_send_model(attempt.model))
                if self.on_resend is not None:
                    await self.on_resend(provider_of(refused_by), candidate)
            token = resending_refused_request.set(resent)
            try:
                return await handler(attempt)
            except Exception as exc:
                if room_dispatch_denied(exc):
                    denial = exc
                elif classify_refusal(exc) is not None:
                    refused.insert(0, (exc, attempt.model))
                raise
            finally:
                resending_refused_request.reset(token)

        return await super().awrap_model_call(request, once)


class RefusalNoticeMiddleware(AgentMiddleware):
    """Answer a final refusal with a notice and keep the refused inputs out of later requests."""

    retry_key_missing: bool = False

    @property
    def name(self) -> str:
        return "RefusalNoticeMiddleware"

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        try:
            readable = cast("list[AnyMessage]", model_copy(request.messages))
            return await handler(request.override(messages=readable))
        except Exception as exc:
            refusal = classify_refusal(exc)
            if refusal is None:
                raise
            notice, first_call = _notice(refusal, request.messages)
            if self.retry_key_missing:
                hint = "대체 모델에 사용할 수 있는 자격증명을 연결해 주세요."
                notice.content = f"{notice.content} {hint}"
            if first_call:
                # Later in the turn the cause may be a tool result, not what the user wrote.
                note_refused_input(request.messages)
            return ModelResponse(result=[notice])


def _notice(refusal: Refusal, messages: Sequence[BaseMessage]) -> tuple[AIMessage, bool]:
    """The notice, and whether the refused request was the turn's first model call.

    The provider does not say which part it refused, so the whole turn so far is left out of
    later requests: the user's inputs and everything the agent and its tools added since.
    """
    inputs = current_inputs(messages)
    since = messages[inputs[-1][0] + 1 :] if inputs else []
    notice = AIMessage(
        content=refusal_notice(refusal),
        response_metadata={
            REFUSED_INPUTS: [human.id or offset for offset, (_, human) in enumerate(inputs)],
            BLOCKED_SLOTS: [
                {"id": m.id, "kind": slot.kind, "key": list(slot.key), "digest": text_digest(text)}
                for m in since
                if m.id is not None
                for slot, text in message_texts(0, m)
            ],
            MODEL_REFUSAL: {"kind": refusal.kind, "category": refusal.category},
        },
    )
    return notice, not since
