from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.mcp_tool_loader import planned_mcp_tools
from app.agent_runtime.runtime.interrupts import under_run_names
from app.agent_runtime.tool_factory import create_tool_for_runtime
from app.approvals.tool_grants import runtime_name
from app.config import settings
from app.migrations.tool_call_names import backfill
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.tool import AgentToolLink, Tool
from app.tool_gateway.bindings import Binding, allocate
from app.tool_gateway.contracts import ToolDescriptor
from app.tool_gateway.registry import ToolNameAmbiguous, link_fields, resolve_name
from app.tool_gateway.saved_calls import restore_call_names, resume_names
from app.tools.keys import ref_of, resolve
from app.tools.risk import ToolRiskMetadata
from app.workflows.pins import agent_fingerprints
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, seed_agent


async def test_old_names_are_filled_once_per_agent_including_lease_aliases(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, first = await seed_agent(db)
    _, _, second = await seed_agent(db)
    scope = {"user_id": TEST_USER_ID, "org_id": TEST_ORG_ID, "tenant_id": TEST_TENANT_ID}
    servers = [
        McpServer(id=uuid4(), **scope, name=label, transport="sse", url="https://example.test/mcp")
        for label in ("Cities", "Places")
    ]
    remote = [McpTool(id=uuid4(), server_id=s.id, name="lookup") for s in servers]
    regular = [
        Tool(id=uuid4(), name=name, definition_key="http_request", **scope)
        for name in ("read data", "send.mail", "금액", "날씨", "task")
    ]
    db.add_all([*servers, *regular])
    await db.flush()
    db.add_all(remote)
    await db.flush()
    db.add_all(
        [AgentToolLink(agent_id=first.id, tool_id=t.id) for t in regular]
        + [AgentMcpToolLink(agent_id=first.id, mcp_tool_id=t.id) for t in remote]
        + [AgentMcpToolLink(agent_id=second.id, mcp_tool_id=remote[0].id)]
    )
    await db.flush()
    pinned = await agent_fingerprints(db, [first.id, second.id])
    conn = await db.connection()
    assert await conn.run_sync(backfill, apply=False, batch_size=1) == 8
    assert await db.scalar(select(AgentToolLink.call_name)) is None
    assert await conn.run_sync(backfill, apply=True, batch_size=1) == 8
    assert await conn.run_sync(backfill, apply=True, batch_size=1) == 0
    assert await agent_fingerprints(db, [first.id, second.id]) == pinned
    normal = {row.tool_id: row for row in await db.scalars(select(AgentToolLink))}
    assert normal[regular[0].id].call_name == "read_data"
    assert normal[regular[1].id].call_aliases == ["send.mail"]
    assert normal[regular[2].id].call_name != normal[regular[3].id].call_name
    for t in regular[2:]:
        assert normal[t.id].call_aliases == []
        assert normal[t.id].call_name not in {"task", "http_request"}
    links = {
        (row.agent_id, row.mcp_tool_id): row for row in await db.scalars(select(AgentMcpToolLink))
    }
    assert links[second.id, remote[0].id].call_name == "lookup"
    configs = []
    for server, tool in zip(servers, remote, strict=True):
        link = links[first.id, tool.id]
        marker = sha256(f"{server.id}\0lookup".encode()).hexdigest()[:8]
        lease = sha256(f"server_id\0{server.id}".encode()).hexdigest()[:16]
        assert link.call_name == f"{server.name.lower()}_{marker}_lookup"
        assert link.call_aliases == [f"srv_{lease}_lookup"]
        configs.append(
            {
                "definition_key": "mcp",
                "name": "lookup",
                "mcp_tool_name": "lookup",
                "mcp_approved_definition": {"input_schema": {"type": "object"}},
                "mcp_server_id": str(server.id),
                "mcp_tool_id": str(tool.id),
                "mcp_server_url": server.url,
                "mcp_server_name": server.name,
                **link_fields(link),
            }
        )
    preview = planned_mcp_tools(configs)
    assert {t.name for t in preview} == {c["call_name"] for c in configs}
    saved = resume_names(preview)
    assert saved["lookup"] is None
    for cfg in configs:
        assert saved[cfg["call_aliases"][0]] == runtime_name(cfg)
    monkeypatch.setenv("TOOL_CALL_NAMES_STORED", "false")
    assert not hasattr(type(settings)(), "tool_call_names_stored")
    assert link_fields(link)["call_name"] == configs[-1]["call_name"]
    assert runtime_name(configs[0]) == configs[0]["call_name"]
    assert normal[regular[1].id].call_aliases == ["send.mail"]


def test_unavailable_and_shared_names_cannot_be_assigned_to_newcomers() -> None:
    first, second = [Binding(uuid4(), "send", "http_request") for _ in range(2)]
    fixed = allocate([first, second], backfill=True)
    assert all(row.call_name != "send" and not row.aliases for row in fixed.values())
    taken = {"send", fixed[first.key].call_name}
    alternative = allocate([first], taken=taken)[first.key]
    assert alternative.call_name not in taken
    assert alternative.call_name.endswith(sha256(first.key.encode()).hexdigest()[:8])


def _send_tool(call_name: str, *aliases: str) -> BaseTool:
    tool = create_tool_for_runtime(
        {
            "tool_id": str(uuid4()),
            "definition_key": "http_request",
            "name": "send",
            "call_name": call_name,
            "call_aliases": list(aliases),
            "parameters": {},
        }
    )
    assert tool is not None
    return tool


def test_old_ambiguous_names_are_refused_without_running_either_tool() -> None:
    tools = [_send_tool("left"), _send_tool("right")]
    assert under_run_names({"send": True}, tools)["right"]
    assert resolve([ref_of(t) for t in tools], "send") is None
    call = {"id": "one", "name": "send", "args": {}}
    update = {"messages": [AIMessage("", tool_calls=[call])]}
    restore_call_names(update, resume_names(tools))
    refusal = update["messages"][-1]
    assert isinstance(refusal, ToolMessage)
    assert refusal.tool_call_id == "one"
    assert refusal.status == "error"
    assert "tool_name_ambiguous" in refusal.content


def test_a_stored_call_name_and_unique_alias_survive_a_new_sibling() -> None:
    tools = [_send_tool("send", "send.mail"), _send_tool("send_second")]
    calls = [
        {"id": "first", "name": "send", "args": {}},
        {"id": "alias", "name": "send.mail", "args": {}},
        {"id": "second", "name": "send_second", "args": {}},
    ]
    update: dict[str, Any] = {"messages": [AIMessage("", tool_calls=calls)]}
    restore_call_names(update, resume_names(tools))
    [message] = update["messages"]
    targets = {call["id"]: call["name"] for call in message.tool_calls}
    assert targets["first"] == targets["alias"] == "send"
    assert targets["second"] == "send_second"


def test_registry_resolves_a_unique_alias_but_never_two_owners() -> None:
    descriptors = [
        ToolDescriptor(
            resource_key=f"mcp:{uuid4()}",
            executor="mcp",
            call_name=name,
            source_name="send.mail",
            aliases=("send.mail",),
            description="",
            input_schema={},
            definition_fingerprint="test",
            destination_fingerprint="test",
            risk=ToolRiskMetadata(),
            account_kind="none",
        )
        for name in ("city_send", "place_send")
    ]
    assert resolve_name(descriptors[:1], "send.mail") == descriptors[0]
    assert resolve_name(descriptors, "place_send") == descriptors[1]
    assert resolve_name(descriptors, "other") is None
    with pytest.raises(ToolNameAmbiguous, match="tool_name_ambiguous"):
        resolve_name(descriptors, "send.mail")
    with pytest.raises(ToolNameAmbiguous, match="tool_name_ambiguous"):
        resolve_name((replace(d, aliases=()) for d in descriptors), "send.mail")


def test_resume_renames_only_unanswered_calls_and_keeps_their_approved_edits() -> None:
    old = "send.mail"
    previous = AIMessage(
        "",
        tool_calls=[
            {"id": "done", "name": old, "args": {"to": "A"}},
            {"id": "pending", "name": old, "args": {"to": "B"}},
            {"id": "ambiguous", "name": "send", "args": {"to": "C"}},
        ],
    )
    receipt = ToolMessage("처리 완료", tool_call_id="done", name=old)
    update: dict[str, Any] = {
        "messages": [previous, receipt],
        "hitl_edited_tool_calls": {
            "pending": {"name": old, "args": {"to": "D"}},
            "ambiguous": {"name": "send", "args": {"to": "E"}},
        },
    }
    restore_call_names(update, {old: "mail_work", "send": None})
    resumed, completed, denied = update["messages"]
    assert completed == receipt
    assert resumed.tool_calls[0] == previous.tool_calls[0]
    assert resumed.tool_calls[1] == {**previous.tool_calls[1], "name": "mail_work"}
    assert update["hitl_edited_tool_calls"] == {
        "pending": {"name": "mail_work", "args": {"to": "D"}}
    }
    assert (denied.tool_call_id, denied.status) == ("ambiguous", "error")
    assert "tool_name_ambiguous" in denied.content


def test_long_name_keeps_the_exact_limit_and_retains_a_unique_older_name() -> None:
    exact = "a" * 64
    longer = exact + "z"
    first = Binding(uuid4(), exact, "http_request")
    second = Binding(uuid4(), longer, "http_request")
    migrated = allocate([second, first], backfill=True)
    assert migrated[first.key].call_name == exact
    renamed = migrated[second.key]
    assert renamed.call_name != exact and len(renamed.call_name) <= 64
    assert renamed.aliases == (longer,)
