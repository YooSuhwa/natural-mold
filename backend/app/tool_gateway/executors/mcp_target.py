from __future__ import annotations

import hashlib
import logging
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import emergency
from app.authz.registration_state import registered
from app.authz.tool_blocks import blocked_tool_ids
from app.config import settings
from app.database import SessionTenant, tenant_session
from app.mcp import review, sdk
from app.mcp.apps import normalize_tool_ui_meta
from app.mcp.discovery import notify_review_needed
from app.mcp.limits import check_size
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.tool_gateway.contracts import ToolCallContext, ToolDescriptor
from app.tool_gateway.executors.mcp_connection import server_transport

logger = logging.getLogger(__name__)


def destination_fingerprint(transport: str, url: str | None) -> str:
    return hashlib.sha256(f"{transport}\0{url or ''}".encode()).hexdigest()


@dataclass(frozen=True, slots=True)
class McpTarget:
    tenant_id: UUID
    org_id: UUID
    user_id: UUID
    agent_id: UUID
    server_id: UUID
    tool_id: UUID

    @classmethod
    def from_config(cls, config: dict[str, Any]) -> McpTarget | None:
        try:
            return cls(
                UUID(str(config["tenant_id"])),
                UUID(str(config["org_id"])),
                UUID(str(config["user_id"])),
                UUID(str(config["agent_id"])),
                UUID(str(config["mcp_server_id"])),
                UUID(str(config["mcp_tool_id"])),
            )
        except (KeyError, ValueError):
            return None

    def matches(self, ctx: ToolCallContext) -> bool:
        return (
            ctx.tenant_id == str(self.tenant_id)
            and ctx.org_id == str(self.org_id)
            and ctx.user_id == str(self.user_id)
            and ctx.agent_id == str(self.agent_id)
        )

    async def _live(
        self, db: AsyncSession, descriptor: ToolDescriptor
    ) -> tuple[McpTool, McpServer] | None:
        pair = (
            await db.execute(
                select(McpTool, McpServer)
                .join(McpServer, McpTool.server_id == McpServer.id)
                .join(AgentMcpToolLink, AgentMcpToolLink.mcp_tool_id == McpTool.id)
                .where(
                    McpTool.id == self.tool_id,
                    McpServer.id == self.server_id,
                    AgentMcpToolLink.agent_id == self.agent_id,
                    AgentMcpToolLink.link_status == "active",
                )
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if pair is None:
            return None
        tool, server = pair
        local = (server.tenant_id, server.org_id) == (self.tenant_id, self.org_id)
        platform = server.is_system and server.tenant_id is None and server.org_id is None
        if not (local or platform) or not registered(server) or server.status == "disabled":
            return None
        if not review.is_usable(tool) or tool.pending_definition is not None:
            return None
        if (
            destination_fingerprint(server.transport, server.url)
            != descriptor.destination_fingerprint
        ):
            return None
        current = review.fingerprint(tool.name, review.Definition.from_row(tool), server.url)
        if current != descriptor.definition_fingerprint or (
            tool.approved_fingerprint and tool.approved_fingerprint != current
        ):
            return None
        if await blocked_tool_ids(db, self.org_id, self.user_id, [self.tool_id]):
            return None
        return tool, server

    def _session(self) -> Any:
        return tenant_session(
            SessionTenant(self.tenant_id, self.user_id), maker=emergency.async_session
        )

    async def available(self, descriptor: ToolDescriptor) -> bool:
        try:
            async with self._session() as db:
                return await self._live(db, descriptor) is not None
        except Exception:
            logger.warning("MCP tool availability check failed for %s", self.tool_id)
            return False

    async def refresh(self, descriptor: ToolDescriptor, connection: dict[str, Any]) -> None:
        try:
            if not await self.available(descriptor) or await emergency.server_stopped(
                self.tenant_id, self.server_id
            ):
                return
            _, tools = await sdk.discover(
                server_transport({**connection, "tools": []}),
                request_timeout=float(settings.mcp_connection_timeout),
            )
            check_size((t.name, t.description, [t.input_schema, t.annotations]) for t in tools)
            found = [
                {
                    "name": item.name,
                    "description": item.description,
                    "input_schema": item.input_schema,
                    "annotations": item.annotations,
                    "metadata": normalize_tool_ui_meta(item.meta) or {},
                }
                for item in tools
            ]
            async with self._session() as db:
                pair = await self._live(db, descriptor)
                if pair is None:
                    return
                _, server = pair
                if server.tenant_id != self.tenant_id:
                    return
                stored = list(
                    await db.scalars(
                        select(McpTool).where(McpTool.server_id == self.server_id).with_for_update()
                    )
                )
                observed = review.observe(stored, found, server.url)
                await db.flush()
                await notify_review_needed(db, server, list(observed.flagged))
                await db.commit()
        except Exception:
            logger.warning("MCP catalog refresh failed for %s", self.server_id)
