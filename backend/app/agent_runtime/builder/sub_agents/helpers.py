"""서브에이전트 공통 헬퍼 — LLM JSON retry + fence strip.

4개 서브에이전트(intent_analyzer, tool_recommender, middleware_recommender,
prompt_generator)가 공유하는 패턴을 추출한다.

전송과 예비 모델 선택은 게이트웨이에서 처리하고 JSON 형식이 잘못됐을 때만 다시 묻는다.
"""

from __future__ import annotations

import asyncio
import functools
import json
import logging
import re
from pathlib import Path
from typing import Any
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.config import get_config
from langgraph.constants import TAG_NOSTREAM

from app.agent_runtime.message_utils import content_to_text
from app.agent_runtime.model_factory import create_chat_model
from app.agent_runtime.run_secrets import add_run_secrets, collect_url_userinfo
from app.agent_runtime.runtime.model_response_content import hit_output_limit
from app.database import async_session, platform_session
from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.credentials import gateway_enabled
from app.llm_gateway.guard import GatewayGuard
from app.llm_gateway.lifetime import model_lifetime
from app.llm_gateway.middleware import invoke_with_fallback
from app.llm_gateway.system_chat import role_model, role_route
from app.services.system_credential_resolver import (
    SystemModelNotConfiguredError,
    resolve_system_model,
)
from app.tenancy.checkpoint_audit import CHECKPOINT_TENANT_KEY

logger = logging.getLogger(__name__)


_KOREAN_REQUEST = re.compile(r"(줘|줘요|세요|[해어아]요|니다)[.!?~]*$")
_ENGLISH_GRAMMAR = frozenset({"a", "an", "the", "that", "for", "to", "me", "named", "called"})
_PROMPTS_DIR = Path(__file__).resolve().parent.parent / "prompts"


@functools.cache
def load_prompt(filename: str) -> str | None:
    """builder/prompts/ 디렉토리에서 프롬프트 파일을 로드한다 (캐시됨).

    파일이 없으면 None을 반환하여 호출자가 fallback을 사용하게 한다.
    """
    path = _PROMPTS_DIR / filename
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.warning("Prompt file not found: %s, using fallback", path)
        return None


_RETRYABLE_STATUS_CODES = {429, 500, 502, 503, 529}
_API_MAX_RETRIES = 2
_API_RETRY_DELAY = 2.0


def strip_code_fences(text: str) -> str:
    """마크다운 코드 펜스(```…```)를 제거한다."""
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else text[3:]
        if text.endswith("```"):
            text = text[:-3]
        text = text.strip()
    return text


async def _system_model(role: str) -> BaseChatModel:
    """The chat model for a system role in the company running this builder graph."""
    config = get_config().get("configurable", {})
    tenant_id = UUID(config[CHECKPOINT_TENANT_KEY])
    async with platform_session("system_llm.resolve", maker=async_session) as db:
        resolved = await resolve_system_model(db, role, tenant_id=tenant_id)
        route = await role_route(db, tenant_id, resolved, "builder")
    values = {resolved.api_key} if resolved.api_key else set()
    collect_url_userinfo(resolved.base_url, values)
    add_run_secrets(values)
    if route is not None:
        spec = CallSpec(
            "builder",
            tenant_id,
            org_id=UUID(config["moldy_org_id"]) if config.get("moldy_org_id") else None,
            user_id=UUID(config["moldy_user_id"]) if config.get("moldy_user_id") else None,
            agent_id=UUID(config["moldy_agent_id"]) if config.get("moldy_agent_id") else None,
            run_id=UUID(config["moldy_run_id"]) if config.get("moldy_run_id") else None,
        )
        return role_model(spec, route)
    return create_chat_model(
        resolved.provider,
        resolved.model_name,
        api_key=resolved.api_key,
        base_url=resolved.base_url,
    )


async def _get_builder_model() -> BaseChatModel:
    """Builder 기본 모델 (system role ``text_primary``)."""
    return await _system_model("text_primary")


async def _get_fallback_model() -> BaseChatModel | None:
    """Builder 폴백 모델 (system role ``text_fallback``). 미설정 시 None."""
    try:
        return await _system_model("text_fallback")
    except SystemModelNotConfiguredError:
        return None


def _is_retryable(exc: Exception) -> bool:
    """재시도 가능한 API 에러인지 판별한다."""
    status = getattr(exc, "status_code", None)
    if status and status in _RETRYABLE_STATUS_CODES:
        return True
    exc_name = type(exc).__name__.lower()
    return any(k in exc_name for k in ("overloaded", "ratelimit", "timeout"))


async def _invoke_with_api_retry(
    model: BaseChatModel,
    messages: list,
    *,
    fallback: BaseChatModel | None = None,
) -> Any:
    """Keep builder drafts private while preserving the run's usage and metrics callbacks."""
    invoke_config: RunnableConfig = {"tags": ["builder:internal", TAG_NOSTREAM]}

    async def send(candidate: BaseChatModel) -> Any:
        return await candidate.ainvoke(messages, config=invoke_config, stream=False)

    if gateway_enabled("builder"):
        choices = [fallback] if fallback is not None and _different(model, fallback) else []
        return await invoke_with_fallback(model, choices, send)
    return await _legacy_invoke(model, messages, invoke_config, fallback)


def _different(primary: BaseChatModel, fallback: BaseChatModel) -> bool:
    first = getattr(primary, "_lease_guard", None)
    next_route = getattr(fallback, "_lease_guard", None)
    if isinstance(first, GatewayGuard) and isinstance(next_route, GatewayGuard):
        return first.route.key != next_route.route.key
    return primary is not fallback


async def _legacy_invoke(
    model: BaseChatModel,
    messages: list,
    invoke_config: RunnableConfig,
    fallback: BaseChatModel | None,
) -> Any:
    last_exc: Exception | None = None
    for attempt in range(_API_MAX_RETRIES):
        try:
            return await model.ainvoke(messages, config=invoke_config, stream=False)
        except Exception as exc:
            if not _is_retryable(exc):
                raise
            last_exc = exc
            logger.warning(
                "API call failed (attempt %d/%d): %s",
                attempt + 1,
                _API_MAX_RETRIES,
                type(exc).__name__,
            )
            if attempt < _API_MAX_RETRIES - 1:
                await asyncio.sleep(_API_RETRY_DELAY * (attempt + 1))

    if fallback:
        logger.info("Falling back to system text_fallback model")
        try:
            return await fallback.ainvoke(messages, config=invoke_config, stream=False)
        except Exception as fallback_exc:
            logger.error("Fallback model also failed: %s", type(fallback_exc).__name__)
            raise fallback_exc from last_exc

    raise last_exc  # type: ignore[misc]


def written_in_korean(user_request: str) -> bool:
    """Whether the first message is Korean; an English sentence may still name something in it."""
    words = user_request.strip().split("\n\n", 1)[0].split()
    korean = sum(any("가" <= char <= "힣" for char in word) for word in words)
    if korean * 2 >= len(words) or any(map(_KOREAN_REQUEST.search, words)):
        return korean > 0
    return korean > 0 and _ENGLISH_GRAMMAR.isdisjoint(map(str.lower, words))


@model_lifetime()
async def invoke_with_json_retry(
    system_prompt: str,
    task_description: str,
    *,
    retry_suffix: str = (
        "\n\n[시스템] 이전 응답이 유효한 JSON이 아니었습니다. 반드시 JSON 형식으로만 응답해주세요."
    ),
    max_retries: int = 2,
) -> Any:
    """LLM을 호출하고 JSON 파싱을 시도한다. 실패 시 재시도한다.

    JSON 파싱 실패는 프롬프트 수정 후 재시도.

    Args:
        system_prompt: 시스템 프롬프트
        task_description: 사용자 메시지 (재시도 시 suffix 추가)
        retry_suffix: 파싱 실패 시 task_description에 추가할 문자열
        max_retries: 최대 시도 횟수

    Returns:
        파싱된 JSON 객체 (dict 또는 list)

    Raises:
        ValueError: max_retries 횟수만큼 파싱 실패 시
    """
    model = await _get_builder_model()
    fallback = await _get_fallback_model()
    description = task_description

    for attempt in range(max_retries):
        response = await _invoke_with_api_retry(
            model,
            [
                {"role": "system", "content": system_prompt},
                HumanMessage(content=description),
            ],
            fallback=fallback,
        )
        content = content_to_text(response.content)
        try:
            text = strip_code_fences(content).lstrip()
            obj, _ = json.JSONDecoder().raw_decode(text)
            return obj
        except (json.JSONDecodeError, ValueError) as exc:
            logger.warning("JSON parsing failed (attempt %d): %s", attempt + 1, exc)
            if attempt < max_retries - 1:
                description += retry_suffix

    raise ValueError(f"JSON parsing failed after {max_retries} attempts")


@model_lifetime()
async def invoke_for_text(
    system_prompt: str,
    task_description: str,
    *,
    min_length: int = 500,
    retry_suffix_template: str = (
        "\n\n[시스템] 이전 응답이 너무 짧았습니다 ({char_count}자). "
        "2000~5000자 범위로 작성해주세요."
    ),
    max_retries: int = 2,
) -> str | None:
    """텍스트로 만든 프롬프트를 받는다. 게이트웨이 경로에서 잘린 답은 사용하지 않는다.

    Args:
        system_prompt: 시스템 프롬프트
        task_description: 사용자 메시지
        min_length: 최소 응답 길이 (이하이면 재시도)
        retry_suffix_template: 재시도 시 추가할 문자열 ({char_count} 치환)
        max_retries: 최대 시도 횟수

    Returns:
        텍스트 응답. 마지막 시도까지 출력 한도에서 잘리면 None.
    """
    model = await _get_builder_model()
    fallback = await _get_fallback_model()
    description = task_description

    if gateway_enabled("builder"):
        max_retries = min(max_retries, 1)
    for attempt in range(max_retries):
        response = await _invoke_with_api_retry(
            model,
            [
                {"role": "system", "content": system_prompt},
                HumanMessage(content=description),
            ],
            fallback=fallback,
        )
        prompt_text = content_to_text(response.content).strip()

        if hit_output_limit(response):
            logger.warning("Generated text was cut at the output limit (attempt %d)", attempt + 1)
            description += (
                "\n\n[시스템] 이전 응답이 출력 한도에서 잘렸습니다. 더 짧게 작성해주세요."
            )
            continue

        char_count = len(prompt_text)
        if char_count < min_length:
            logger.warning(
                "Generated text too short (%d chars, attempt %d)",
                char_count,
                attempt + 1,
            )
            if attempt < max_retries - 1:
                description += retry_suffix_template.format(char_count=char_count)
                continue
        return prompt_text

    return None
