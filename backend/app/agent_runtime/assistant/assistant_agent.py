"""Assistant v2 에이전트 — build_agent + 35개 도구 바인딩.

assistant/prompt.md를 시스템 프롬프트로 로드하고,
read/write/clarify 도구를 바인딩한다.
"""

from __future__ import annotations

import functools
import logging
import uuid
from pathlib import Path
from typing import Any

from langchain_core.language_models import BaseChatModel
from langgraph.checkpoint.base import BaseCheckpointSaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.assistant.tools.clarify_tools import build_clarify_tools
from app.agent_runtime.assistant.tools.helpers import get_agent_with_eager_load
from app.agent_runtime.assistant.tools.read_tools import build_read_tools
from app.agent_runtime.assistant.tools.write_tools import build_write_tools
from app.agent_runtime.checkpointer import get_checkpointer
from app.agent_runtime.model_factory import create_chat_model
from app.agent_runtime.runtime_component_builder import build_agent
from app.agent_runtime.runtime_policy import ASSISTANT_RUNTIME_POLICY
from app.agent_runtime.thread_checkpointers import assistant_checkpointer
from app.authz.assistant_scope import WRITE
from app.authz.org_context import OrgContext
from app.config import settings
from app.error_codes import agent_not_found
from app.services.system_credential_resolver import resolve_system_model

logger = logging.getLogger(__name__)

_PROMPT_PATH = Path(__file__).resolve().parent / "prompt.md"


@functools.cache
def _load_system_prompt() -> str:
    """Assistant 시스템 프롬프트를 파일에서 로드한다 (캐시됨)."""
    try:
        return _PROMPT_PATH.read_text(encoding="utf-8")
    except FileNotFoundError:
        logger.warning("Assistant prompt file not found: %s, using fallback", _PROMPT_PATH)
        return (
            "You are Moldy Agent Assistant, an AI that modifies existing "
            "agent configurations. Always VERIFY before MODIFY."
        )


_TEMPLATE_INTRO = "When writing system prompts, use this structure:\n"
_PROCEDURE_INTRO = (
    "When writing system prompts, use this structure. Do not write tool names or a tool "
    "list: Moldy adds the tools of each run after the prompt when it runs. Describe only "
    "the work procedure.\n"
)
_TOOL_GUIDELINES = (
    "## Tool Guidelines\n"
    "### `{tool_name}`\n"
    "- Purpose: [what it does, 1-2 sentences]\n"
    "- When: [specific trigger conditions, 2-4 items]\n"
    "- Caution: [what to avoid, 2-4 items]\n\n"
)
_PROMPT_SYNC = (
    (
        "5. SYNC prompt: Update system prompt when adding/removing resources\n",
        "5. SYNC prompt: Update system prompt when removing resources or adding a "
        "middleware, subagent or skill; never write an added tool's name or usage into it\n",
    ),
    (
        "4. update_system_prompt → Add usage guidelines (skills only when explicit "
        "behavioral changes are needed)\n",
        "4. update_system_prompt → Add usage guidelines for a middleware or subagent (skills "
        "only when explicit behavioral changes are needed). Skip this step for a tool: Moldy "
        "adds the tools of each run after the prompt, so do not write its name or usage\n",
    ),
    (
        "- ALWAYS update system prompt after adding/removing resources\n",
        "- ALWAYS update system prompt after removing resources or adding a middleware, "
        "subagent or skill\n"
        "- NEVER write an added tool's name or usage into the system prompt\n",
    ),
)


def _system_prompt() -> str:
    """The assistant's prompt; with ``tool_manifest_prompt_enabled`` its instruction template
    has no ``## Tool Guidelines`` section and asks for the work procedure only, and adding a
    tool no longer writes its usage into the agent's instructions (4-3, stage 4)."""
    prompt = _load_system_prompt()
    if not settings.tool_manifest_prompt_enabled:
        return prompt
    prompt = prompt.replace(_TOOL_GUIDELINES, "").replace(_TEMPLATE_INTRO, _PROCEDURE_INTRO)
    for old, new in _PROMPT_SYNC:
        prompt = prompt.replace(old, new)
    return prompt


def _assistant_write_interrupt_on(write_tools: list[Any]) -> dict[str, Any]:
    return {
        tool.name: {
            "allowed_decisions": ["approve", "reject"]
            if tool.name == "install_inspected_skill"
            else ["approve", "edit", "reject"]
        }
        for tool in write_tools
        if isinstance(getattr(tool, "name", None), str) and tool.name
    }


async def build_assistant_agent(
    db: AsyncSession,
    agent_id: uuid.UUID,
    context: OrgContext,
    thread_id: str,
) -> Any:
    """Assistant 에이전트를 생성한다.

    Args:
        db: DB 세션 (도구가 DB에 직접 접근)
        agent_id: 대상 에이전트 ID
        user_id: 사용자 ID
        thread_id: 대화 스레드 ID (checkpointer용)

    Returns:
        CompiledStateGraph — build_agent의 반환값
    """
    if await get_agent_with_eager_load(db, agent_id, context, permission=WRITE) is None:
        raise agent_not_found()
    resolved = await resolve_system_model(db, "text_primary")
    model: BaseChatModel = create_chat_model(
        resolved.provider,
        resolved.model_name,
        api_key=resolved.api_key,
        base_url=resolved.base_url,
    )

    checkpointer = await assistant_checkpointer(
        db, thread_id, agent_id, context, saver=get_checkpointer
    )
    return compile_assistant(db, agent_id, context, model, checkpointer)


def compile_assistant(
    db: AsyncSession,
    agent_id: uuid.UUID,
    context: OrgContext,
    model: BaseChatModel,
    checkpointer: BaseCheckpointSaver[Any],
    *,
    conversation_id: uuid.UUID | None = None,
) -> Any:
    read_tools = build_read_tools(db, agent_id, context)
    write_tools = (
        build_write_tools(db, agent_id, context)
        if conversation_id is None
        else build_write_tools(db, agent_id, context, conversation_id=conversation_id)
    )
    if settings.skill_intake_chat_enabled and conversation_id is not None:
        from app.authz.conversation_scope import load_private_conversation
        from app.database import tenant_sessions
        from app.skills.intake.tools import build

        async def check(session):
            if not await load_private_conversation(
                session, conversation_id, context
            ) or not await get_agent_with_eager_load(session, agent_id, context, permission=WRITE):
                raise agent_not_found()

        inspect, install = build(
            context, tenant_sessions(context), check, conversation=conversation_id
        )
        read_tools.append(inspect)
        write_tools.extend(install)
    clarify_tools = build_clarify_tools()
    tools = read_tools + write_tools + clarify_tools

    return build_agent(
        model=model,
        tools=tools,  # type: ignore[arg-type]  # StructuredTool은 BaseTool 호환 (langchain runtime 동작 OK)
        system_prompt=_system_prompt(),
        middleware=[],
        interrupt_on=_assistant_write_interrupt_on(write_tools),
        checkpointer=checkpointer,
        name=f"assistant_{str(agent_id)[:8]}",
        runtime_policy=ASSISTANT_RUNTIME_POLICY,
    )
