"""Bound model sends during research and drafting without replaying a partial stream."""

import logging
from copy import copy

from langchain.agents.middleware import ModelRequest, ModelRetryMiddleware
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from langchain_openai import ChatOpenAI
from openai import APIConnectionError, APIStatusError, AsyncOpenAI

from app.agent_runtime.gateway_cost import GatewayChatOpenAI
from app.agent_runtime.lease_provider_retry_policy import is_retryable_provider_error
from app.agent_runtime.runtime.direct_stream_retry import _OutputBoundary
from app.agent_runtime.runtime.model_refusal import (
    classify_refusal,
    provider_of,
    resending_refused_request,
)
from app.agent_runtime.stream_retry_policy import PartialModelStreamError, room_dispatch_denied
from app.guardrails.public_sources import PUBLIC_WEB_TOOLS

logger = logging.getLogger(__name__)


def _authoring(request: ModelRequest) -> bool:
    if not any(getattr(t, "name", None) == "compose_studio_draft" for t in request.tools):
        return False
    latest = None
    prior_work = False
    for message in reversed(request.messages):
        if isinstance(message, HumanMessage):
            if latest is not None:
                if (
                    not latest.content
                    or latest.content != message.content
                    or latest.additional_kwargs != message.additional_kwargs
                ):
                    return False
                if prior_work:
                    return True
            latest = message
        if isinstance(message, AIMessage) and any(
            c["name"] in {"compose_studio_draft", "read_studio_reference"}
            for c in message.tool_calls
        ):
            if latest is None:
                return True
            prior_work = True
    return False


def _after_research(request: ModelRequest) -> bool:
    for message in reversed(request.messages):
        if not isinstance(message, ToolMessage):
            break
        if message.name in PUBLIC_WEB_TOOLS:
            return True
    return False


def _single_attempt(request: ModelRequest):
    model = getattr(request, "model", None)
    if (type(model) is not ChatOpenAI and type(model) is not GatewayChatOpenAI) or provider_of(
        model
    ) != "openai_compatible":
        return None
    if not _authoring(request) and not _after_research(request):
        return None
    root = model.root_async_client
    if (
        type(root) is not AsyncOpenAI
        or not root.max_retries
        or model.async_client is not root.chat.completions
    ):
        return None
    client = root.with_options(max_retries=0)
    return model.model_copy(
        update={
            "root_async_client": client,
            "async_client": client.chat.completions,
            "max_retries": 0,
        }
    )


def _next_step(system: SystemMessage | None, timeouts: int) -> SystemMessage:
    reminder = (
        "직전 요청은 모델의 첫 응답이 오기 전에 시간이 초과됐습니다. "
        "이전 단계의 결과와 사용자가 지시한 범위를 그대로 유지하세요. "
        "이미 완료된 호출은 반복하지 마세요. "
        "문서를 만드는 중이면 파일 전체를 한 번에 구성하려 하지 말고 "
        "필요한 다음 한 단계만 진행하세요. 긴 초안은 짧은 부분으로 나눠 "
        "compose_studio_draft로 작성하고 반환된 draft를 다음 호출의 base에 넣으세요. "
        "표지나 공통부만 실행하지 말고 요청한 분량과 파일 저장 단계를 모두 작성한 뒤 "
        "마지막 호출에서만 complete=true로 검토를 준비하세요. "
        "아직 필요한 자료만 확인하고 검토·저장 승인 절차는 그대로 따르세요."
    )
    if timeouts > 1:
        reminder += (
            " 응답 지연이 반복됐습니다. 다음 호출에는 하나의 짧은 작업만 넣으세요. "
            "설계가 길어지면 우선 결정된 공통부를 초안에 남기세요. "
            "입력·권한이 불확실할 때는 임의로 작업을 실행하지 마세요."
        )
    if system is None:
        return SystemMessage(content=reminder)
    content = system.content
    updated = (
        content + "\n\n" + reminder
        if isinstance(content, str)
        else [*content, {"type": "text", "text": reminder}]
    )
    return system.model_copy(update={"content": updated})


class StudioAwareRetry(ModelRetryMiddleware):
    @property
    def name(self) -> str:
        return "ModelRetryMiddleware"

    async def awrap_model_call(self, request, handler):
        single = _single_attempt(request)
        if single is None:
            return await super().awrap_model_call(request, handler)
        timeouts = 0
        policy = copy(self)

        def retryable(exc: Exception) -> bool:
            if not is_retryable_provider_error(exc):
                return False
            if isinstance(exc, APIConnectionError):
                return (
                    not resending_refused_request.get()
                    and not room_dispatch_denied(exc)
                    and classify_refusal(exc) is None
                )
            check = self.retry_on
            return check(exc) if callable(check) else isinstance(exc, check)

        policy.retry_on = retryable

        async def attempt(current):
            nonlocal timeouts
            boundary = _OutputBoundary()
            updated = current.override(model=boundary.attach(single))
            if timeouts:
                logger.info("studio_model_retry prior_timeouts=%d", timeouts)
                if _authoring(current):
                    updated = updated.override(
                        system_message=_next_step(current.system_message, timeouts)
                    )
            try:
                return await handler(updated)
            except Exception as exc:
                if boundary.started and retryable(exc):
                    raise PartialModelStreamError() from exc
                if isinstance(exc, APIStatusError) and exc.status_code == 504:
                    timeouts += 1
                raise

        return await ModelRetryMiddleware.awrap_model_call(policy, request, attempt)
