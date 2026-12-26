"""Tool approval views and conversation grants (approval-modes-plan 3.3, 3.5, Q5).

* ``agent_tools``: the agent's tools by resource key (``app.tools.keys``) with the name a
  run gives them and their risk levels.
* ``agent_parts``: its skills (parts of ``execute_in_skill``) and its child agents (parts
  of ``task``); a setting names these by key only (tool-governance-plan 3.8).
* ``keyed_settings``: the agent's settings with names rewritten to keys where a name means
  one tool; the rest are reported (the screen shows them as needing a look).
* ``live`` / ``grant`` / ``revoke``: "allow for this conversation". Only the conversation's
  owner makes or revokes one (the routes gate the conversation), only for a tool the agent
  has and ``tool_modes.grantable`` allows, and every change is audited. A grant is stored
  under the tool's key; the caller may name the tool by key or by a name only one tool
  carries (anything else is refused). Changing the agent's tool approval settings revokes
  its conversations' grants (``revoke_for_agent``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Final

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import ToolApprovalPolicyV1, resolve_runtime_policy
from app.approvals.attached import agent_skills
from app.approvals.tool_modes import grantable
from app.authz.audit_actions import APPROVAL_GRANT_CREATED, APPROVAL_GRANT_REVOKED
from app.authz.org_context import OrgContext
from app.exceptions import AppError
from app.guardrails.tool_risk import ToolRiskPolicy, level_of
from app.models.conversation import Conversation
from app.models.conversation_tool_grant import ConversationToolGrant
from app.services import audit_service
from app.tool_gateway.registry import stored_name
from app.tools.keys import (
    ToolRef,
    agent_ref,
    ambiguous_names,
    builtin_key,
    ref_from_config,
    resolve,
    skill_ref,
)
from app.tools.risk import ToolRiskLevel, execute_in_skill_risk, risk_from_tool_config

FILESYSTEM_WRITE_TOOLS: Final = ("write_file", "edit_file")


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def runtime_name(config: dict[str, Any]) -> str:
    """The name a run gives this tool (``tool_factory`` / ``mcp_tool_loader`` rules)."""
    from app.agent_runtime.tool_factory import (
        _safe_tool_name,
        create_builtin_tool,
        registry_tool_name,
    )
    from app.tools.registry import registry

    if name := stored_name(config):
        return name
    key = str(config.get("definition_key") or "")
    if key == "mcp":
        return str(config.get("mcp_tool_name") or config.get("name") or "mcp")
    if key.startswith("builtin:"):
        tool = create_builtin_tool(key)
        if tool is not None:
            return tool.name
    definition = registry.get(key) if key else None
    if definition is not None:
        return registry_tool_name(config, definition)
    return _safe_tool_name(str(config.get("name") or key or "tool"))


async def agent_tools(
    db: AsyncSession, agent: Any, context: OrgContext
) -> list[tuple[ToolRef, ToolRiskLevel]]:
    """The root agent's tools a setting can name, with their risk levels."""
    from app.services.chat.runtime_context import build_tools_config

    found: dict[str, tuple[ToolRef, ToolRiskLevel]] = {}
    configs = await build_tools_config(
        agent, context=context, db=db, conversation_id=None, read_only=True
    )
    for config in configs:
        ref = ref_from_config(config, name=runtime_name(config))
        found[ref.key] = (ref, risk_from_tool_config(config).risk_level)
    if _linked_skills(agent, context):
        ref = ToolRef(builtin_key("execute_in_skill"), "execute_in_skill")
        found[ref.key] = (ref, execute_in_skill_risk().risk_level)
    policy = resolve_runtime_policy(agent.runtime_policy).effective
    from app.config import settings

    if (
        settings.artifact_revisions
        and settings.document_editor_enabled
        and (agent.runtime_policy is None or policy.filesystem.mode == "artifact_write")
    ):
        pdf = ToolRef(builtin_key("export_saved_pdf"), "export_saved_pdf")
        found[pdf.key] = (pdf, ToolRiskLevel.WRITE_INTERNAL)
    if policy.filesystem.mode == "artifact_write":
        for name in FILESYSTEM_WRITE_TOOLS:
            found.setdefault(builtin_key(name), (ToolRef(builtin_key(name), name), level_of(name)))
    return sorted(found.values(), key=lambda item: (item[0].name, item[0].key))


def _linked_skills(agent: Any, context: OrgContext) -> list[dict[str, Any]]:
    """The linked skills to name, shared ones too once sharing is enforced. A run decides
    which of them it may use."""
    from app.authz.runtime_access_planner import runtime_access_enforced
    from app.services.chat.runtime_context import build_agent_skills

    if runtime_access_enforced():
        return agent_skills(agent, agent.skill_links)
    return build_agent_skills(agent, context)


def agent_parts(agent: Any, context: OrgContext) -> list[tuple[ToolRef, str]]:
    """The agent's skills and child agents as a setting names them, with their kind."""
    found: dict[str, tuple[ToolRef, str]] = {}
    for skill in _linked_skills(agent, context):
        ref = skill_ref(skill)
        found[ref.key] = (ref, "skill")
    for link in agent.sub_agent_links:
        child = link.sub_agent
        if child is None or child.runtime_profile != "standard":
            continue
        ref = agent_ref(child.id, child.name)
        found[ref.key] = (ref, "agent")
    return sorted(found.values(), key=lambda item: (item[1] != "skill", item[0].name, item[0].key))


def keyed_settings(
    settings: ToolApprovalPolicyV1 | None,
    refs: list[ToolRef],
    parts: Iterable[ToolRef] = (),
) -> tuple[ToolApprovalPolicyV1 | None, list[str]]:
    """Settings keyed by resource key, and the entries that name no single tool.

    ``parts`` (skills, child agents) are kept under their key and never found by name.
    """
    if settings is None or not settings.tools:
        return settings, []
    keys = {ref.key for ref in refs}
    part_keys = {part.key for part in parts}
    tools: dict[str, Any] = {}
    unresolved: list[str] = []
    for name, value in settings.tools.items():
        if name in part_keys:
            tools[name] = value
            continue
        ref = resolve(refs, name)
        if ref is None:
            unresolved.append(name)
        elif name in keys or ref.key not in settings.tools:
            tools[ref.key] = value
    return settings.model_copy(update={"tools": tools}), sorted(unresolved)


async def list_live(db: AsyncSession, conversation_id: uuid.UUID) -> list[ConversationToolGrant]:
    rows = await db.execute(
        select(ConversationToolGrant)
        .where(
            ConversationToolGrant.conversation_id == conversation_id,
            ConversationToolGrant.revoked_at.is_(None),
        )
        .order_by(ConversationToolGrant.created_at, ConversationToolGrant.id)
    )
    return list(rows.scalars())


def settings_of(agent: Any) -> ToolApprovalPolicyV1 | None:
    return resolve_runtime_policy(agent.runtime_policy).effective.tool_approval


async def live(db: AsyncSession, conversation_id: uuid.UUID) -> frozenset[str]:
    rows = await db.execute(
        select(ConversationToolGrant.tool_name).where(
            ConversationToolGrant.conversation_id == conversation_id,
            ConversationToolGrant.revoked_at.is_(None),
        )
    )
    return frozenset(rows.scalars())


def not_grantable(tool: str) -> AppError:
    return AppError(
        "TOOL_GRANT_NOT_ALLOWED",
        "이 도구는 대화 동안 허용할 수 없습니다",
        status=422,
        details={"tool": tool},
    )


async def grant(
    db: AsyncSession,
    context: OrgContext,
    conversation: Conversation,
    tool: str,
    *,
    agent: Any,
    company: ToolRiskPolicy | None,
) -> ConversationToolGrant:
    """Allow ``tool`` for this conversation (idempotent while a live grant exists)."""
    tools = await agent_tools(db, agent, context)
    levels = {ref.key: level for ref, level in tools}
    refs = [ref for ref, _ in tools]
    ref = resolve(refs, tool)
    from app.approvals.overrides import overlay, read

    if ref is None or not grantable(
        ref,
        levels[ref.key],
        settings=overlay(settings_of(agent), await read(db, context, agent.id)),
        company=company,
        ambiguous=ref.name in ambiguous_names(refs),
    ):
        raise not_grantable(tool)
    level = levels[ref.key]
    existing = await db.scalar(
        select(ConversationToolGrant).where(
            ConversationToolGrant.conversation_id == conversation.id,
            ConversationToolGrant.tool_name == ref.key,
            ConversationToolGrant.revoked_at.is_(None),
        )
    )
    if existing is not None:
        return existing
    row = ConversationToolGrant(
        conversation_id=conversation.id, tool_name=ref.key, granted_by=context.user_id
    )
    db.add(row)
    await db.flush()
    await _audit(db, context, conversation, APPROVAL_GRANT_CREATED, ref, level.value)
    return row


async def revoke(
    db: AsyncSession,
    context: OrgContext,
    conversation: Conversation,
    tool: str,
    *,
    ref: ToolRef | None = None,
) -> bool:
    """Revoke the grant stored as ``tool``; with ``ref``, under its key or its name too."""
    stored = {tool} | ({ref.key, ref.name, *ref.aliases} if ref is not None else set())
    result = await db.execute(
        update(ConversationToolGrant)
        .where(
            ConversationToolGrant.conversation_id == conversation.id,
            ConversationToolGrant.tool_name.in_(stored),
            ConversationToolGrant.revoked_at.is_(None),
        )
        .values(revoked_at=_now(), revoked_reason="revoked")
        .execution_options(synchronize_session=False)
    )
    revoked = bool(result.rowcount)  # type: ignore[attr-defined]
    if revoked:
        await _audit(
            db, context, conversation, APPROVAL_GRANT_REVOKED, ref or ToolRef(tool, tool), None
        )
    return revoked


async def revoke_for_agent(db: AsyncSession, agent_id: uuid.UUID) -> int:
    """Every live grant in the agent's conversations (its tool approval settings changed)."""
    conversations = select(Conversation.id).where(Conversation.agent_id == agent_id)
    result = await db.execute(
        update(ConversationToolGrant)
        .where(
            ConversationToolGrant.conversation_id.in_(conversations),
            ConversationToolGrant.revoked_at.is_(None),
        )
        .values(revoked_at=_now(), revoked_reason="settings_changed")
        .execution_options(synchronize_session=False)
    )
    return int(result.rowcount or 0)  # type: ignore[attr-defined]


async def _audit(
    db: AsyncSession,
    context: OrgContext,
    conversation: Conversation,
    action: str,
    tool: ToolRef,
    level: str | None,
) -> None:
    await audit_service.record_event(
        db,
        actor_type="user",
        actor_user_id=context.user_id,
        owner_user_id=context.user_id,
        action=action,
        target_type="conversation",
        target_id=conversation.id,
        target_owner_user_id=conversation.user_id,
        outcome="success",
        metadata={
            "tool": tool.name,
            "tool_key": tool.key,
            "risk_level": level,
            "agent_id": str(conversation.agent_id) if conversation.agent_id else None,
        },
    )


__all__ = [
    "Conversation",
    "agent_parts",
    "agent_tools",
    "grant",
    "keyed_settings",
    "list_live",
    "live",
    "not_grantable",
    "revoke",
    "revoke_for_agent",
    "runtime_name",
    "settings_of",
]
