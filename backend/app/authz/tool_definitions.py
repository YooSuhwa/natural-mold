"""Revalidate the exact direct tool link, including credential-free MCP servers."""

from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True)
class DefinitionPin:
    kind: str
    resource_id: UUID
    version: str
    required: bool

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
        return {
            "execution_definition": [self.kind, str(self.resource_id), self.version, self.required]
        }


async def current_definition(
    db: AsyncSession, ctx: OrgContext, agent_id: UUID, pin: DefinitionPin
) -> bool:
    def scoped(row: McpServer | Tool) -> bool:
        return registered(row) and (
            (row.tenant_id, row.org_id) == (ctx.tenant_id, ctx.org_id)
            or (row.is_system and row.tenant_id is None and row.org_id is None)
        )

    key = pin.resource_id
    if pin.kind == "mcp":
        pair = (
            await db.execute(
                select(McpTool, McpServer, AgentMcpToolLink.required)
                .join(McpServer, McpServer.id == McpTool.server_id)
                .join(AgentMcpToolLink, AgentMcpToolLink.mcp_tool_id == McpTool.id)
                .where(
                    McpTool.id == key,
                    AgentMcpToolLink.agent_id == agent_id,
                    AgentMcpToolLink.link_status == "active",
                )
                .execution_options(populate_existing=True)
                .with_for_update(of=[McpTool, McpServer, AgentMcpToolLink])
            )
        ).one_or_none()
        if not pair:
            return False
        tool, server, required = pair
        return (
            scoped(server)
            and review.is_usable(tool)
            and pin == DefinitionPin.mcp(ctx.tenant_id, tool, server, required)
            and not await blocked_tool_ids(db, ctx.org_id, ctx.user_id, [key])
        )
    link = (
        await db.execute(
            select(Tool, AgentToolLink.required)
            .join(AgentToolLink, AgentToolLink.tool_id == Tool.id)
            .where(
                Tool.id == key,
                AgentToolLink.agent_id == agent_id,
                AgentToolLink.link_status == "active",
            )
            .execution_options(populate_existing=True)
            .with_for_update(of=[Tool, AgentToolLink])
        )
    ).one_or_none()
    return bool(
        link
        and link[0].enabled
        and scoped(link[0])
        and pin == DefinitionPin.function(ctx.tenant_id, *link)
    )
