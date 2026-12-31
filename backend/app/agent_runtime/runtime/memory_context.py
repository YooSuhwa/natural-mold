"""장기 기억 컨텍스트 로딩 + 회상 브리프 + 쓰기 정책 (BE-S10 분리).

주의: ``memory_service``/DB 세션 함수-로컬 import 는 기존 코드 그대로 유지한다
— 인자 주입으로의 역전은 BE-S4(Stage 5) 작업이며 여기서는 순수 이동만 한다.
"""

from __future__ import annotations

import logging
import uuid as _uuid
from functools import partial
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.memory_paths import allowed_scopes_for, memory_access
from app.agent_runtime.runtime.shared_memo import (
    load_shared_memo,
    memo_governed,
    memory_session,
    render_shared_memo_prompt,
)
from app.agent_runtime.runtime_config import AgentConfig, OrganizationChatConfig
from app.agent_runtime.runtime_hydration_guard import assert_pre_marker
from app.authz.org_context import OrgContext

logger = logging.getLogger(__name__)


def _parse_uuid(value: str | None) -> _uuid.UUID | None:
    if not value:
        return None
    try:
        return _uuid.UUID(str(value))
    except (TypeError, ValueError):
        return None


_RECALLED_MEMORY_PREVIEW_CHARS = 200


def _preview(content: str) -> str:
    content = str(content or "").strip()
    if len(content) > _RECALLED_MEMORY_PREVIEW_CHARS:
        content = content[:_RECALLED_MEMORY_PREVIEW_CHARS] + "…"
    return content


def _recalled_memory_briefs(records: list[Any], *, path: str = "auto") -> list[dict[str, Any]]:
    return [
        {
            "id": str(record.id),
            "scope": record.scope,
            "content": _preview(record.content),
            "path": path,
        }
        for record in records
    ]


def _profile_briefs(lines: Any) -> list[dict[str, Any]]:
    briefs = []
    for kind, line in lines:
        briefs.append(
            {
                "id": line.sources[0] if line.sources else None,
                "line_id": line.id,
                "scope": "user" if kind == "user_profile" else "agent",
                "content": _preview(line.text),
                "path": "profile",
            }
        )
    return briefs


def recall_session(context: OrgContext) -> Any:
    """Scoped ranking session. For prepared runs the owner persists the selected recall."""
    from app.database import async_session, tenant_session

    return tenant_session(context, maker=async_session)


def write_scopes(run_path: str, read_scopes: str | None) -> str | None:
    """The tiers a run's write tools reach: what it reads, narrowed by what its path may
    write (a schedule writes this agent's memory only)."""
    access = memory_access(run_path)
    if read_scopes is None or not access.write_tools:
        return None
    user = access.user_scope and read_scopes in ("user", "both")
    agent = access.agent_scope and read_scopes in ("agent", "both")
    if user and agent:
        return "both"
    return "user" if user else "agent" if agent else None


def shared_memo_access(cfg: AgentConfig, profile: str, *, proposals: bool = False) -> str | None:
    """How this run may use the agent's shared memo: ``propose`` a change, ``read`` it, or not
    at all. ``profile`` holds the memo of a governed run."""
    if proposals:
        return "propose"
    mounted = bool(cfg.agent_id) and not memo_governed() and memory_access(cfg.run_path).memo_mount
    return "read" if mounted or "<shared_agent_notes>" in profile else None


async def _load_memory_context(cfg: AgentConfig) -> tuple[str, list[dict[str, Any]]]:
    """Load the person's profile plus recall briefs.

    Returns ``(profile, briefs)`` — ``briefs`` feed the ``moldy.memory_recalled``
    stream-head event so the chat can show which memories informed this run.
    """
    assert_pre_marker("_load_memory_context")
    return await load_memory_context_in(cfg, None)


async def load_memory_context_in(
    cfg: AgentConfig, db: AsyncSession | None
) -> tuple[str, list[dict[str, Any]]]:
    """``_load_memory_context`` reading through ``db`` (the prepared adapter's
    locked transaction); ``None`` is the legacy fresh-session read. Governed runs
    (F-09) also get the agent's shared memo, framed as reference material."""
    prompt, briefs = await _user_memory_context_in(cfg, db)
    memo = render_shared_memo_prompt(await load_shared_memo(cfg, db))
    if memo:
        prompt = f"{prompt}\n\n{memo}" if prompt else memo
    return prompt, briefs


async def _user_memory_context_in(
    cfg: AgentConfig, db: AsyncSession | None
) -> tuple[str, list[dict[str, Any]]]:
    """Plan 15 (5.0, 5.4): the profile documents go in the system prompt.
    ``cfg.memory_recalls_placed`` holds the recalls that the root agent's model calls carry in
    front of their questions, and ``search_memory`` reads the rest."""
    assert_pre_marker("_load_memory_context")

    cfg.memory_recall_block = None
    cfg.memory_recalls_placed = ()
    cfg.memory_search_scopes = None
    if cfg.room_execution is not None:
        cfg.recalled_memories = None
        return "", []
    user_uuid = _parse_uuid(cfg.user_id)
    if user_uuid is None:
        return "", []
    agent_uuid = _parse_uuid(cfg.agent_id)
    try:
        from app.services import memory_service

        async with memory_session(db, cfg) as session:
            policy = await memory_service.resolve_effective_policy(
                session,
                context=cfg.org_context,
                agent_id=agent_uuid,
                persist_defaults=db is None,
            )
            if not policy.read_enabled:
                return "", []
            scopes = allowed_scopes_for(cfg.run_path, policy.allowed_scopes)
            if scopes is None:
                return "", []
            profile = await memory_service.run_profile(
                session,
                context=cfg.org_context,
                agent_id=agent_uuid,
                user_scope=scopes in ("user", "both"),
                agent_scope=scopes in ("agent", "both"),
                run_id=cfg.memory_run_id if cfg.run_path == "trigger" else None,
            )
    except Exception:
        logger.warning("memory prompt load failed", exc_info=True)
        return "", []

    cfg.memory_search_scopes = scopes
    briefs = _profile_briefs(profile.lines)
    if cfg.memory_run_id:
        recall = await memory_service.run_recall(
            partial(recall_session, cfg.org_context),
            context=cfg.org_context,
            run_id=cfg.memory_run_id,
            scopes=scopes,
            agent_id=agent_uuid,
            exclude=profile.source_ids,
            owner=db,
            local_only=cfg.independent_job,
            question_id=cfg.regenerated_question,
        )
        cfg.memory_recall_block = recall.block or None
        cfg.memory_recalls_placed = recall.placed
        briefs.extend(_recalled_memory_briefs(list(recall.records)))
    return profile.prompt or "", briefs


async def _memory_write_policy_for_run(cfg: AgentConfig, *, is_trigger_mode: bool) -> str:
    return await memory_write_policy_in(cfg, None, is_trigger_mode=is_trigger_mode)


async def memory_write_policy_in(
    cfg: AgentConfig, db: AsyncSession | None, *, is_trigger_mode: bool
) -> str:
    """``_memory_write_policy_for_run`` reading through ``db`` (``None`` = own session)."""
    assert_pre_marker("_memory_write_policy_for_run")
    user_uuid = _parse_uuid(cfg.user_id)
    if (
        cfg.room_execution is not None
        or (isinstance(cfg, OrganizationChatConfig) and not cfg.memory_writes_allowed)
        or user_uuid is None
        or not memory_access(cfg.run_path).write_tools
    ):
        return "off"
    is_trigger_mode = is_trigger_mode or cfg.run_path == "trigger"
    agent_uuid = _parse_uuid(cfg.agent_id)
    try:
        from app.services import memory_service

        async with memory_session(db, cfg) as session:
            policy = await memory_service.resolve_effective_policy(
                session,
                context=cfg.org_context,
                agent_id=agent_uuid,
                persist_defaults=db is None,
            )
            chosen = policy.trigger_write_policy if is_trigger_mode else policy.write_policy
            if chosen == "off":
                return chosen
            axes = await memory_service.record_axes(
                session, cfg.org_context, agent_uuid, peek=db is not None
            )
            return "off" if axes["records"] == "off" else chosen
    except Exception:
        logger.warning("memory write policy load failed", exc_info=True)
        return "off"
