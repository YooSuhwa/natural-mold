"""Revalidate the exact direct tool link, including credential-free MCP servers."""

from collections.abc import Collection
from dataclasses import dataclass, field
from typing import Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.registration_state import fingerprint, registered
from app.authz.tool_blocks import blocked_tool_ids
from app.mcp import review
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.tool import AgentToolLink, Tool

EXECUTION_KEYS: Final = "execution_keys"


@dataclass(frozen=True, slots=True)
class DefinitionPin:
    kind: str
    resource_id: UUID
    version: str
    required: bool
    keys: tuple[UUID, ...] | None = field(default=None, repr=False, compare=False)
    """The accounts that a skill was connected to, or None where that was not kept. Runs compare
    pins and hash their text, and one that was pinned without this goes on as it was."""

    @classmethod
    def mcp(cls, tenant: UUID, tool: McpTool, server: McpServer, required: bool):
        from app.chat_recovery.identity import recovery_digest

        version = recovery_digest(
            tenant,
            "mcp-definition",
            [
                str(server.id),
                fingerprint(server),
                server.headers,
                server.env_vars,
                tool.name,
                tool.approved_fingerprint,
                review.approved_definition(tool),
                tool.approval_default,
                server.approval_default,
            ],
        )
        return cls("mcp", tool.id, version, required)

    @classmethod
    def function(cls, tenant: UUID, tool: Tool, required: bool):
        from app.chat_recovery.identity import recovery_digest

        version = recovery_digest(
            tenant,
            "registered-function",
            [
                tool.definition_key,
                tool.name,
                tool.description,
                tool.parameters,
                tool.credential_mode,
                str(tool.credential_id),
                tool.approval_default,
            ],
        )
        return cls("tool", tool.id, version, required)

    def fields(self) -> dict:
        fields: dict = {
            "execution_definition": [self.kind, str(self.resource_id), self.version, self.required]
        }
        if self.keys is not None:
            fields[EXECUTION_KEYS] = [str(key) for key in self.keys]
        return fields


def _in_scope(ctx: OrgContext, row: McpServer | Tool) -> bool:
    return registered(row) and (
        (row.tenant_id, row.org_id) == (ctx.tenant_id, ctx.org_id)
        or (row.is_system and row.tenant_id is None and row.org_id is None)
    )


async def mcp_definitions_current(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, pins: Collection[DefinitionPin]
) -> bool:
    """Whether every pinned MCP tool is still attached to the agent the way it was pinned.

    One statement holds them all, in the order of their ids. A run asks at each of its
    boundaries, and an agent can have hundreds of tools.
    """
    if not pins:
        return True
    ids = {pin.resource_id for pin in pins}
    rows = await db.execute(
        select(McpTool, McpServer, AgentMcpToolLink.required)
        .join(McpServer, McpServer.id == McpTool.server_id)
        .join(AgentMcpToolLink, AgentMcpToolLink.mcp_tool_id == McpTool.id)
        .where(
            McpTool.id.in_(ids),
            AgentMcpToolLink.agent_id == agent_id,
            AgentMcpToolLink.link_status == "active",
        )
        .order_by(McpTool.id)
        .execution_options(populate_existing=True)
        .with_for_update(of=[McpTool, McpServer, AgentMcpToolLink])
    )
    current = {
        DefinitionPin.mcp(ctx.tenant_id, tool, server, required)
        for tool, server, required in rows
        if _in_scope(ctx, server) and review.is_usable(tool)
    }
    return current.issuperset(pins) and not await blocked_tool_ids(db, ctx.org_id, ctx.user_id, ids)


async def function_definitions_current(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, pins: Collection[DefinitionPin]
) -> bool:
    """The same for the tools registered in Moldy."""
    if not pins:
        return True
    rows = await db.execute(
        select(Tool, AgentToolLink.required)
        .join(AgentToolLink, AgentToolLink.tool_id == Tool.id)
        .where(
            Tool.id.in_({pin.resource_id for pin in pins}),
            AgentToolLink.agent_id == agent_id,
            AgentToolLink.link_status == "active",
        )
        .order_by(Tool.id)
        .execution_options(populate_existing=True)
        .with_for_update(of=[Tool, AgentToolLink])
    )
    current = {
        DefinitionPin.function(ctx.tenant_id, tool, required)
        for tool, required in rows
        if tool.enabled and _in_scope(ctx, tool)
    }
    return current.issuperset(pins)
