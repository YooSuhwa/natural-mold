"""Follow-up suggestion generation (composer ghost text).

Generates ONE short follow-up prompt the user is likely to send next, from the
tail of the conversation, using the operator-selected system LLM (ADR-019
``text_primary``). Fail-safe by design: any failure — unconfigured system
model, provider error, empty output — returns ``None`` and the frontend simply
doesn't show the ghost. This must never block or degrade the chat itself.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.gateway_cost import capture_gateway_cost
from app.authz.conversation_scope import load_private_conversation, resolve_conversation_actor
from app.config import settings
from app.guardrails.policy import resolve
from app.guardrails.run import guard_for
from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.credentials import auxiliary_chat, gateway_enabled, system_route
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.services import chat_service, followup_usage
from app.services.system_credential_resolver import (
    SystemModelNotConfiguredError,
    resolve_system_model,
)

logger = logging.getLogger(__name__)

E2E_FOLLOWUP_SUGGESTION = "방금 답변을 표로 정리해줘"

_MAX_TAIL_MESSAGES = 6
_MAX_MESSAGE_CHARS = 1500
_MAX_SUGGESTION_CHARS = 120

_SYSTEM_PROMPT = (
    "너는 채팅 입력창의 자동 제안 기능이다. 대화 기록을 보고 사용자가 다음에 "
    "보낼 법한 후속 요청을 정확히 한 문장, 한국어로 제안한다.\n"
    "- 따옴표·번호·불릿 없이 제안 문장만 출력한다.\n"
    "- 60자 이내로 짧고 실행 가능한 요청이어야 한다.\n"
    "- 방금 어시스턴트가 한 작업을 자연스럽게 잇는 요청이어야 한다."
)


def _content_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif (
                isinstance(block, dict)
                and block.get("type") == "text"
                and isinstance(block.get("text"), str)
            ):
                parts.append(block["text"])
        return "\n".join(parts)
    return ""


def _sanitize_suggestion(raw: str) -> str | None:
    """모델 출력 → 제안 한 줄. 불릿/따옴표/코드펜스 장식 제거 + 길이 상한."""

    for line in raw.splitlines():
        text = line.strip()
        if not text or text.startswith("```"):
            continue
        text = text.lstrip("-*•").strip()
        head = text.split(" ", 1)
        if len(head) == 2 and head[0].rstrip(".)").isdigit():
            text = head[1].strip()
        text = text.strip('"“”‘’`').strip()
        if not text:
            continue
        if len(text) > _MAX_SUGGESTION_CHARS:
            text = text[:_MAX_SUGGESTION_CHARS].rstrip()
        return text
    return None


def _transcript_tail(messages: list[Any]) -> str | None:
    tail = [
        message
        for message in messages
        if getattr(message, "role", None) in {"user", "assistant"}
        and isinstance(getattr(message, "content", None), str)
        and message.content.strip()
    ][-_MAX_TAIL_MESSAGES:]
    if not tail:
        return None
    lines = []
    for message in tail:
        speaker = "사용자" if message.role == "user" else "어시스턴트"
        lines.append(f"{speaker}: {message.content[:_MAX_MESSAGE_CHARS]}")
    return "\n".join(lines)


async def _guarded_transcript(
    db: AsyncSession, conversation: Conversation, transcript: str
) -> str | None:
    """The transcript as the agent's guardrail lets it leave (plan §3.4.1); ``None``: blocked.

    The suggestion call is outside the agent, so its middleware does not see it.
    """
    agent = await db.get(Agent, conversation.agent_id) if conversation.agent_id else None
    rules = (
        await resolve(db, conversation.tenant_id, agent.id, agent.runtime_profile)
        if agent
        else None
    )
    guard = guard_for(rules, conversation.tenant_id)
    if guard is None:
        return transcript
    [checked] = await guard.check([transcript], "llm_send")
    return None if checked.blocked else checked.text


async def generate_followup_suggestion(
    db: AsyncSession,
    conversation: Conversation,
    user_id: uuid.UUID,
) -> str | None:
    """Return ONE follow-up suggestion for the conversation tail, or ``None``."""

    if settings.e2e_scripted_model_enabled:
        if settings.e2e_fixture_locale == "en":
            return "Summarize this in a table."
        return E2E_FOLLOWUP_SUGGESTION

    try:
        context = await resolve_conversation_actor(db, conversation.id, user_id)
        run = await followup_usage.latest_turn(db, context, conversation.id)
        if run is None:
            return None
        run_id = run.id
        resolved = await resolve_system_model(db, "text_primary", tenant_id=context.tenant_id)
        messages = await chat_service.list_messages_from_checkpointer(
            db,
            conversation,
            user_id,
            context=context,
            audience="model",
        )
        transcript = _transcript_tail(messages)
        if transcript is None:
            return None
        transcript = await _guarded_transcript(db, conversation, transcript)
        if transcript is None:
            return None

        from langchain_core.messages import HumanMessage, SystemMessage

        spec = CallSpec(
            "followup",
            context.tenant_id,
            context.org_id,
            context.user_id,
            run.agent_id,
            origin_run_id=run_id,
        )
        gateway = gateway_enabled(spec.purpose)
        if await load_private_conversation(db, conversation.id, context) is None:
            return None
        catalog = await followup_usage.system_catalog_model(db, context, resolved)
        route = system_route(resolved, catalog)
        if not await followup_usage.claim_suggestion(db, context, conversation.id, run_id):
            return None
        result = None
        with capture_gateway_cost() as receipt:
            try:
                async with auxiliary_chat(spec, route, enabled=gateway) as model:
                    result = await model.ainvoke(
                        [
                            SystemMessage(content=_SYSTEM_PROMPT),
                            HumanMessage(content=f"대화 기록:\n{transcript}\n\n후속 요청 제안:"),
                        ]
                    )
            finally:
                await followup_usage.settle_suggestion(
                    db,
                    context,
                    run_id,
                    resolved,
                    catalog,
                    result,
                    receipt.cost,
                    gateway_booked=gateway,
                )
        if await load_private_conversation(db, conversation.id, context) is None:
            return None
        return _sanitize_suggestion(_content_text(getattr(result, "content", "")))
    except SystemModelNotConfiguredError:
        return None
    except Exception as exc:
        logger.warning("followup suggestion generation failed error=%s", type(exc).__name__)
        return None
