"""Populate missing model names from the binding columns available at gw01."""

from __future__ import annotations

from collections import defaultdict
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.engine import Connection
from sqlalchemy.sql.selectable import TableClause

from app.tool_gateway.bindings import Binding, allocate, reserved_names


def _links(name: str, target: str) -> TableClause:
    return sa.table(
        name,
        sa.column("agent_id", sa.Uuid()),
        sa.column(target, sa.Uuid()),
        sa.column("call_name", sa.String(64)),
        sa.column("call_aliases", sa.JSON()),
    )


_TOOLS = _links("agent_tools", "tool_id")
_MCP = _links("agent_mcp_tools", "mcp_tool_id")


def _write(bind: Connection, table: TableClause, target: str, rows: list[dict]) -> None:
    if rows:
        bind.execute(
            table.update()
            .where(
                table.c.agent_id == sa.bindparam("agent"),
                table.c[target] == sa.bindparam("target"),
                table.c.call_name.is_(None),
            )
            .values(call_name=sa.bindparam("name"), call_aliases=sa.bindparam("aliases")),
            rows,
        )


def _batch(bind: Connection, ids: list[UUID], apply: bool) -> int:
    tools = sa.table(
        "tools", sa.column("id", sa.Uuid()), sa.column("name"), sa.column("definition_key")
    )
    remote = sa.table(
        "mcp_tools",
        sa.column("id", sa.Uuid()),
        sa.column("name"),
        sa.column("server_id", sa.Uuid()),
    )
    servers = sa.table("mcp_servers", sa.column("id", sa.Uuid()), sa.column("name"))
    regular = (
        sa.select(_TOOLS, tools.c.name, tools.c.definition_key)
        .select_from(_TOOLS.join(tools, tools.c.id == _TOOLS.c.tool_id))
        .where(_TOOLS.c.agent_id.in_(ids))
    )
    mcp = (
        sa.select(_MCP, remote.c.name, remote.c.server_id, servers.c.name)
        .select_from(
            _MCP.join(remote, remote.c.id == _MCP.c.mcp_tool_id).join(
                servers, servers.c.id == remote.c.server_id
            )
        )
        .where(_MCP.c.agent_id.in_(ids))
    )
    pending: dict[UUID, list[Binding]] = defaultdict(list)
    used: dict[UUID, set[str]] = defaultdict(set)
    for agent, tid, call, aliases, name, definition in bind.execute(regular):
        if call is None:
            pending[agent].append(Binding(tid, name, definition))
        else:
            used[agent].update(reserved_names(call, aliases, name, definition))
    for agent, tid, call, aliases, name, server_id, label in bind.execute(mcp):
        if call is None:
            pending[agent].append(Binding(tid, name, "mcp", server_id, label))
        else:
            used[agent].update(reserved_names(call, aliases, name, "mcp"))
    local_updates, mcp_updates = [], []
    for agent, bindings in pending.items():
        assigned = allocate(bindings, taken=used[agent], backfill=True)
        for row in bindings:
            identity = assigned[row.key]
            updates = mcp_updates if row.server_id else local_updates
            updates.append(
                {
                    "agent": agent,
                    "target": row.id,
                    "name": identity.call_name,
                    "aliases": list(identity.aliases),
                }
            )
    if apply:
        _write(bind, _TOOLS, "tool_id", local_updates)
        _write(bind, _MCP, "mcp_tool_id", mcp_updates)
    return len(local_updates) + len(mcp_updates)


def backfill(bind: Connection, *, apply: bool, batch_size: int = 250) -> int:
    if batch_size < 1:
        raise ValueError("batch_size must be positive")
    missing = sa.union(
        sa.select(_TOOLS.c.agent_id).where(_TOOLS.c.call_name.is_(None)),
        sa.select(_MCP.c.agent_id).where(_MCP.c.call_name.is_(None)),
    ).subquery()
    page = sa.select(missing.c.agent_id).order_by(missing.c.agent_id).limit(batch_size)
    after = None
    total = 0
    while True:
        query = page if after is None else page.where(missing.c.agent_id > after)
        ids = list(bind.scalars(query))
        if not ids:
            return total
        total += _batch(bind, ids, apply)
        after = ids[-1]
