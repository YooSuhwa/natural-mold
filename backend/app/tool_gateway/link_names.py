"""Assign gateway names to newly authorized agent links before flushing them."""

from __future__ import annotations

import uuid

from sqlalchemy import literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.tool import AgentToolLink, Tool
from app.tool_gateway.bindings import Binding, allocate, reserved_names


async def assign_tool_names(
    db: AsyncSession,
    agent_id: uuid.UUID | None,
    links: list[AgentToolLink],
    mcp_links: list[AgentMcpToolLink],
) -> None:
    """Name pending links after attach authorization and before flushing either collection."""
    pending = {link.tool_id: link for link in links if not link.call_name}
    pending_mcp = {link.mcp_tool_id: link for link in mcp_links if not link.call_name}
    if not pending and not pending_mcp:
        return
    used: set[str] = set()
    for item in [*links, *mcp_links]:
        if item.call_name:
            used.add(item.call_name)
        used.update(item.call_aliases or ())
    bindings = []
    with db.no_autoflush:
        if agent_id is not None:
            for relation, model, definition in (
                (AgentToolLink, Tool, Tool.definition_key),
                (AgentMcpToolLink, McpTool, literal("mcp")),
            ):
                reserved = await db.execute(
                    select(relation.call_name, relation.call_aliases, model.name, definition)
                    .outerjoin(model)
                    .where(relation.agent_id == agent_id, relation.call_name.is_not(None))
                )
                for row in reserved:
                    used.update(reserved_names(*row))
        if pending:
            tools = await db.execute(
                select(Tool.id, Tool.name, Tool.definition_key).where(Tool.id.in_(pending))
            )
            bindings.extend(Binding(*row) for row in tools)
        if pending_mcp:
            remote = await db.execute(
                select(McpTool.id, McpTool.name, McpTool.server_id).where(
                    McpTool.id.in_(pending_mcp)
                )
            )
            bindings.extend(Binding(tid, name, "mcp", server_id) for tid, name, server_id in remote)
    names = allocate(bindings, taken=used)
    for tid, link in pending.items():
        link.call_name = names[f"tool:{tid}"].call_name
    for mid, mcp_link in pending_mcp.items():
        mcp_link.call_name = names[f"mcp:{mid}"].call_name
