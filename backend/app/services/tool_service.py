"""Tool domain service (BE-S2) + assistant/builder catalog shim.

Owns Tool CRUD queries, mutations and side effects (audit records) for
:mod:`app.routers.tools`; routers keep HTTP concerns only (schema conversion,
``Depends`` guards, commits). Also keeps the read-only catalog view the
Builder/Assistant sub-agents consume (``get_tools_catalog``).

Transaction policy: the service ``flush``es, the calling router ``commit``s.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, Request
from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from app.approvals import registrations
from app.authz import registration
from app.authz.candidates import candidate_predicate
from app.authz.org_context import OrgContext
from app.authz.private_actor import (
    PrivateResourceActor,
    require_private_actor,
    resolve_private_actor,
)
from app.authz.resource_gate import TOOL, gate_list, gate_row
from app.authz.scoping import private_scope_predicate, resource_candidates, same_private_scope
from app.authz.service import AuthzService
from app.credentials.validation import require_credential_use
from app.dependencies import CurrentUser
from app.error_codes import tool_not_found
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.skill import Skill
from app.models.tool import Tool
from app.schemas.tool import ToolCreate, ToolPatch
from app.services import audit_service
from app.tools.execution_scope import ToolRunOptions, ToolRunTarget
from app.tools.registry import registry as tool_registry
from app.tools.runner import ToolRunResult, run_tool
from app.tools.tier_hold import held, keep_tier
from app.tools.tiers import tool_tier


async def load_owned(
    db: AsyncSession,
    tool_id: uuid.UUID,
    context: OrgContext,
    *,
    authz: AuthzService | None = None,
    permission: str = "can_view",
) -> Tool:
    """Owner/platform candidate (legacy answer); with ``authz`` also ``tool#permission``."""

    async def legacy() -> Tool:
        await resolve_private_actor(
            db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
        )
        row = await db.scalar(
            resource_candidates(select(Tool), Tool, context).where(Tool.id == tool_id)
        )
        if row is None:
            raise tool_not_found()
        return row

    if authz is None:
        return await legacy()
    return await gate_row(authz, db, context, TOOL, tool_id, permission, legacy)


async def _reload(
    db: AsyncSession, tool_id: uuid.UUID, context: OrgContext, authz: AuthzService | None
) -> Tool:
    if authz is None or not authz.enforces("tool"):
        return await load_owned(db, tool_id, context)
    row = await db.get(Tool, tool_id)
    if row is None:
        raise tool_not_found()
    return row


async def _hold(db: AsyncSession, tool: Tool) -> Tool:
    """The tool held for a change, while it still belongs to whom the caller was checked for."""
    same_owner = same_private_scope(Tool, tool)
    row = await db.scalar(held(select(Tool).where(Tool.id == tool.id, same_owner)))
    if row is None:
        raise tool_not_found()
    return row


async def list_tools(
    db: AsyncSession,
    context: OrgContext,
    *,
    definition_key: str | None = None,
    enabled: bool | None = None,
    authz: AuthzService | None = None,
) -> list[Tool]:
    await require_private_actor(db, context)

    async def page(where: ColumnElement[bool] | None = None) -> list[Tool]:
        stmt = (
            resource_candidates(select(Tool), Tool, context)
            if where is None
            else select(Tool).where(where).execution_options(autoflush=False)
        )
        if definition_key is not None:
            stmt = stmt.where(Tool.definition_key == definition_key)
        if enabled is not None:
            stmt = stmt.where(Tool.enabled == enabled)
        return list((await db.execute(stmt.order_by(Tool.created_at.desc()))).scalars().all())

    rows = [] if authz is not None and authz.enforces("tool") else await page()
    if authz is None:
        return rows
    pool = candidate_predicate(Tool, "tool", context, platform=True)
    return await gate_list(
        authz, context, "tool", "can_use", rows, lambda t: t.id, candidates=lambda: page(pool)
    )


async def create_tool(
    db: AsyncSession, *, context: OrgContext, data: ToolCreate, authz: AuthzService | None = None
) -> Tool:
    await resolve_private_actor(
        db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    )
    admitted = await registration.admit(db, context, "tool")
    if tool_registry.get(data.definition_key) is None:
        raise HTTPException(status_code=400, detail=f"unknown definition '{data.definition_key}'")
    await require_credential_use(
        db, credential_id=data.credential_id, context=context, authz=authz, allow_company=True
    )

    tool = Tool(
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        definition_key=data.definition_key,
        name=data.name,
        description=data.description,
        parameters=data.parameters,
        credential_id=data.credential_id,
        enabled=data.enabled,
    )
    db.add(tool)
    await db.flush()
    if admitted.needs_review:
        await registrations.hold(db, tool, actor_id=context.user_id)
    return tool


async def update_tool(
    db: AsyncSession,
    *,
    tool: Tool,
    context: OrgContext,
    data: ToolPatch,
    authz: AuthzService | None = None,
) -> int | None:
    """Returns the tier the edit would have lowered."""
    tool = await _reload(db, tool.id, context, authz)
    if "credential_id" in data.model_fields_set:
        await require_credential_use(
            db, credential_id=data.credential_id, context=context, authz=authz, allow_company=True
        )
    tool = await _hold(db, tool)
    tier = tool_tier(tool)
    if (data.name is not None and data.name != tool.name) or (
        data.description is not None and data.description != tool.description
    ):
        tool.search_text = None
    if data.name is not None:
        tool.name = data.name
    if data.description is not None:
        tool.description = data.description
    if data.parameters is not None:
        tool.parameters = data.parameters
    if "credential_id" in data.model_fields_set:
        tool.credential_id = data.credential_id
    if data.enabled is not None:
        tool.enabled = data.enabled
    kept = keep_tier(tool, tier, tool_tier(tool))
    await db.flush()
    return kept


async def delete_tool(
    db: AsyncSession, *, tool: Tool, context: OrgContext, authz: AuthzService | None = None
) -> None:
    tool = await _hold(db, await _reload(db, tool.id, context, authz))
    await db.delete(tool)
    await db.flush()


async def run_tool_instance(
    db: AsyncSession,
    target: ToolRunTarget,
    runtime_args: Mapping[str, JsonValue] | None,
    authz: AuthzService | None = None,
) -> ToolRunResult:
    """Execute an exact-scope tool and stamp its last use only on success."""
    tool = await _reload(db, target.tool_id, target.context, authz)
    result = await run_tool(db, target, ToolRunOptions(tool_registry, runtime_args))
    if result.success:
        tool.last_used_at = datetime.now(UTC).replace(tzinfo=None)
    return result


async def record_tool_audit(
    db: AsyncSession,
    *,
    user: CurrentUser,
    request: Request,
    action: str,
    tool: Tool,
    outcome: str = "success",
    reason_code: str | None = None,
    reason_message: str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    await audit_service.record_self_event(
        db,
        user,
        action=action,
        target_type="tool",
        target_id=tool.id,
        target_name=tool.name,
        outcome=outcome,
        reason_code=reason_code,
        reason_message=reason_message,
        request=request,
        metadata={"definition_key": tool.definition_key, **(metadata or {})},
    )


async def get_tools_catalog(db: AsyncSession, context: OrgContext) -> list[dict[str, Any]]:
    """Return the user's available items: ``Tool`` + ``McpTool`` + ``Skill``.

    Each item carries a ``kind`` field (``"tool" | "mcp" | "skill"``) so the
    builder phase3 추천기 LLM 이 상황에 맞는 종류를 선택할 수 있고, phase8
    confirm 이 종류별로 적절한 link 테이블에 매칭한다.
    """

    await require_private_actor(db, context)
    tool_rows = await db.execute(
        resource_candidates(
            select(Tool.id, Tool.name, Tool.description, Tool.definition_key), Tool, context
        ).where(Tool.registration_state == "approved")
    )
    items: list[dict[str, Any]] = [
        {
            "id": str(row.id),
            "kind": "tool",
            "name": row.name,
            "description": row.description or "",
            "definition_key": row.definition_key,
        }
        for row in tool_rows.all()
    ]

    mcp_rows = await db.execute(
        select(
            McpTool.id,
            McpTool.name,
            McpTool.description,
            McpTool.enabled,
            McpServer.id.label("server_id"),
            McpServer.name.label("server_name"),
        )
        .join(McpServer, McpServer.id == McpTool.server_id)
        .where(
            private_scope_predicate(McpServer, context),
            McpTool.enabled.is_(True),
            McpTool.review_state == "approved",
            McpServer.registration_state == "approved",
        )
    )
    items.extend(
        {
            "id": str(row.id),
            "kind": "mcp",
            "name": row.name,
            "description": row.description or "",
            "server_id": str(row.server_id),
            "server_name": row.server_name,
            "enabled": bool(row.enabled),
        }
        for row in mcp_rows.all()
    )

    skill_rows = await db.execute(
        select(Skill.id, Skill.name, Skill.description, Skill.slug).where(
            private_scope_predicate(Skill, context)
        )
    )
    items.extend(
        {
            "id": str(row.id),
            "kind": "skill",
            "name": row.name,
            "description": row.description or "",
            "slug": row.slug,
        }
        for row in skill_rows.all()
    )

    return items
