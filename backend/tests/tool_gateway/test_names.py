from __future__ import annotations

import re
import uuid
from hashlib import sha256
from typing import Any

import pytest
from httpx import AsyncClient
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.mcp_strict_loader import load_selected_mcp_tools_strict
from app.agent_runtime.mcp_tool_loader import planned_mcp_tools
from app.agent_runtime.runtime.connection_guard_order import (
    ProtectedApprovalMiddleware,
    with_saved_names,
)
from app.agent_runtime.skill_tool_dependencies import build_skill_dependency_tool_configs
from app.agent_runtime.tool_factory import create_tool_for_runtime
from app.approvals.asked_calls import asked_cards_scope
from app.approvals.tool_grants import runtime_name
from app.migrations.tool_call_names import backfill
from app.models.tool import AgentToolLink, Tool
from app.services.chat.runtime_context import build_tools_config, get_agent_with_tools
from app.tool_gateway.names import call_name
from app.tools.keys import ref_of
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, seed_agent
from tests.test_asked_calls import APPROVE, RULE, WHERE, Model, ask, cards, says
from tests.test_asked_calls import saver as saver


def registered(name: str) -> Tool:
    return Tool(
        name=name,
        definition_key="http_request",
        parameters={"url": "https://example.test", "method": "GET"},
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )


async def attach_account(client: AsyncClient, tool: Tool) -> None:
    body = {"name": "Tickets", "definition_key": "http_bearer", "data": {"token": "fixture"}}
    response = await client.post("/api/credentials", json=body)
    assert response.status_code == 201, response.text
    tool.credential_id = uuid.UUID(response.json()["id"])


@pytest.mark.parametrize("name", ["task", "read_file", "call_tool", "tool_search"])
def test_a_new_link_never_uses_a_reserved_name(name: str) -> None:
    assert call_name(name, "mcp", "mcp:9", set()) == (f"{name}_{sha256(b'mcp:9').hexdigest()[:8]}")


async def test_two_korean_http_tools_keep_the_same_names_in_settings_policy_and_runtime(
    db: AsyncSession, client: AsyncClient
) -> None:
    _, model, _ = await seed_agent(db)
    weather, exchange = registered("날씨 조회"), registered("환율 조회")
    db.add_all([weather, exchange])
    await db.commit()
    tool_ids = [str(weather.id), str(exchange.id)]
    response = await client.post(
        "/api/agents",
        json={
            "name": "도구 호출",
            "system_prompt": "정보를 확인합니다.",
            "model_id": str(model.id),
            "tool_ids": tool_ids,
        },
    )
    assert response.status_code == 201, response.text
    agent = response.json()
    policy = await client.get(f"/api/agents/{agent['id']}/tool-approval")
    assert policy.status_code == 200, policy.text
    names = {r["key"]: r["name"] for r in policy.json()["tools"] if r["key"].startswith("tool:")}
    assert len(set(names.values())) == 2, names
    assert names == {f"tool:{row['id']}": row["call_name"] for row in agent["tools"]}
    labels = {r["key"]: r["label"] for r in policy.json()["tools"]}
    assert labels[f"tool:{weather.id}"] == "날씨 조회"
    assert labels[f"tool:{exchange.id}"] == "환율 조회"
    assert {label for key, label in labels.items() if key.startswith("builtin:")} <= {None}
    context = unit_context(TEST_USER_ID)
    loaded = await get_agent_with_tools(db, uuid.UUID(agent["id"]), context)
    assert loaded is not None
    configs = await build_tools_config(loaded, context=context, db=db, read_only=True)
    for config in configs:
        tool = create_tool_for_runtime(config)
        assert tool is not None
        assert tool.name == names[f"tool:{config['tool_id']}"]
        assert re.fullmatch("[A-Za-z][A-Za-z0-9_-]{0,63}", tool.name)
        assert tool.description.startswith(config["name"])
    assert {c["name"] for c in configs} == {"날씨 조회", "환율 조회"}
    response = await client.put(
        f"/api/agents/{agent['id']}", json={"tool_ids": list(reversed(tool_ids))}
    )
    assert response.status_code == 200, response.text
    assert names == {f"tool:{row['id']}": row["call_name"] for row in response.json()["tools"]}


async def test_a_new_tool_cannot_rename_an_existing_one(
    db: AsyncSession, client: AsyncClient
) -> None:
    _, model, _ = await seed_agent(db)
    first, second = registered("lookup"), registered("lookup")
    db.add_all([first, second])
    await db.commit()
    response = await client.post(
        "/api/agents",
        json={
            "name": "호출",
            "system_prompt": "정보를 확인합니다.",
            "model_id": str(model.id),
            "tool_ids": [str(first.id)],
        },
    )
    assert response.status_code == 201, response.text
    agent_id = response.json()["id"]
    first.name = "renamed"
    await db.commit()
    response = await client.put(
        f"/api/agents/{agent_id}", json={"tool_ids": [str(second.id), str(first.id)]}
    )
    assert response.status_code == 200, response.text
    names = {r["id"]: r.get("call_name") for r in response.json()["tools"]}
    mark = sha256(f"tool:{second.id}".encode()).hexdigest()[:8]
    assert names == {str(first.id): "lookup", str(second.id): f"lookup_{mark}"}


async def test_mcp_preview_and_lease_preserve_the_remote_name_for_invocation() -> None:
    async def run() -> str:
        return "weather"

    async def discover(_key, _config, _inject) -> list[BaseTool]:
        return [StructuredTool.from_function(coroutine=run, name="forecast", description="Get")]

    configs = [
        {
            "definition_key": "mcp",
            "mcp_server_id": str(uuid.uuid4()),
            "mcp_server_url": f"https://{city}.example.test/mcp",
            "mcp_tool_id": str(uuid.uuid4()),
            "mcp_tool_name": "forecast",
            "mcp_approved_definition": {"description": "Get", "input_schema": {"type": "object"}},
            "name": "forecast",
            "call_name": f"forecast_{city}",
        }
        for city in ("seoul", "busan")
    ]
    expected = {"forecast_seoul", "forecast_busan"}
    preview = planned_mcp_tools(configs)
    loaded = await load_selected_mcp_tools_strict(configs, discover=discover)
    assert {t.name for t in preview} == expected
    assert {item.tool.name for item in loaded} == expected
    for item in loaded:
        assert item.mcp_tool_name == "forecast"
        assert ref_of(item.tool).name == runtime_name(item.config) == item.tool.name
        assert ref_of(item.tool).key == f"mcp:{item.config['mcp_tool_id']}"


def test_skills_use_the_name_exposed_to_the_model() -> None:
    cfg = {"definition_key": "research_search", "name": "검색", "call_name": "find_sources"}
    injected = build_skill_dependency_tool_configs(
        agent_skills=[{"execution_profile": {"tool_dependencies": ["research_search"]}}],
        existing_tool_configs=[cfg],
        agent_id=None,
        user_id=None,
    )
    assert [runtime_name(row) for row in injected] == ["find_sources"]


@pytest.mark.parametrize(
    "mode", ["attach", "already-attached", "backfill", "reconnect", "reconnect-all", "pending"]
)
async def test_a_saved_ambiguous_http_call_cannot_reach_a_new_tool(
    db: AsyncSession,
    client: AsyncClient,
    saver: InMemorySaver,
    mode: str,
) -> None:
    _, _, agent = await seed_agent(db)
    old = "http_request"
    weather, rates, added = registered("날씨 조회"), registered("환율 조회"), registered(old)
    db.add_all([weather, rates, added])
    await db.flush()
    db.add_all([AgentToolLink(agent_id=agent.id, tool_id=t.id) for t in (weather, rates)])
    await db.commit()
    context = unit_context(TEST_USER_ID)
    executed: list[str] = []

    def simulated(tool: BaseTool) -> BaseTool:
        async def invoke() -> str:
            executed.append(ref_of(tool).key)
            return "ok"

        return StructuredTool.from_function(
            name=tool.name, description=tool.description, coroutine=invoke, metadata=tool.metadata
        )

    async def graph(message: AIMessage) -> Any:
        loaded = await get_agent_with_tools(db, agent.id, context)
        assert loaded is not None
        configs = await build_tools_config(loaded, context=context, db=db, read_only=True)
        tools = []
        for config in configs:
            tool = create_tool_for_runtime(config)
            assert tool is not None
            tools.append(simulated(tool))
        approval = ProtectedApprovalMiddleware(interrupt_on={old: RULE})
        return create_agent(
            Model(messages=iter([message])),
            tools,
            checkpointer=saver,
            middleware=with_saved_names([approval], tools),
        )

    initial = await graph(says(ask(old, {}, "saved")))
    await initial.ainvoke({"messages": [("user", "조회")]}, WHERE, durability="sync")
    [card] = await cards()
    assert card.calls == ((old, {}),)
    conn = await db.connection()
    if mode != "pending":
        await conn.run_sync(backfill, apply=True)
    if mode == "already-attached":
        db.add(AgentToolLink(agent_id=agent.id, tool_id=added.id, call_name=old))
    if mode == "backfill":
        db.add(AgentToolLink(agent_id=agent.id, tool_id=added.id))
        await db.flush()
        assert await conn.run_sync(backfill, apply=True) == 1
        assert await conn.run_sync(backfill, apply=True) == 0
    await db.commit()

    async def attach(*tools: Tool) -> dict[str, str]:
        response = await client.put(
            f"/api/agents/{agent.id}", json={"tool_ids": [str(t.id) for t in tools]}
        )
        assert response.status_code == 200, response.text
        return {t["id"]: t["call_name"] for t in response.json()["tools"]}

    if mode == "reconnect":
        await attach(weather)
    if mode == "reconnect-all":
        await attach()
    names = await attach(weather, rates, added)
    with asked_cards_scope([card]):
        resumed = await graph(AIMessage("완료"))
        result = await resumed.ainvoke(
            Command(resume={"decisions": [APPROVE]}), WHERE, durability="sync"
        )
    assert not executed, (names, executed, added.id)
    [reply] = [m for m in result["messages"] if isinstance(m, ToolMessage)]
    assert reply.status == "error" and "tool_name_ambiguous" in reply.content
    if mode == "already-attached":
        assert names[str(added.id)] == old
    else:
        suffix = sha256(f"tool:{added.id}".encode()).hexdigest()[:8]
        assert names[str(added.id)] == f"{old}_{suffix}"
