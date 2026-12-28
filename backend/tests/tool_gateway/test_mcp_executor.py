from __future__ import annotations

from datetime import datetime
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import pytest
from apscheduler.triggers.cron import CronTrigger
from apscheduler.triggers.interval import IntervalTrigger
from httpx import AsyncClient
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler
from app.agent_runtime import mcp_tool_loader
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.config import settings
from app.mcp import review, sdk
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.organization import Tenant
from app.tool_gateway.langchain import GatewayTool
from app.tool_gateway.search import tool_search
from app.tools.tiers import mcp_tier
from tests.test_mcp_call_limit import _linked_config, _run_config
from tests.tool_gateway.dispatch_policy import allow_registered_call
from tests.tool_gateway.test_tool_search import _call, _Script


@pytest.mark.parametrize("transport", ["streamable_http", "sse"])
async def test_run_lists_approved_tools_without_discovery(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, transport: str
) -> None:
    linked = await _linked_config(client, db, transport=transport)
    config = await _run_config(db, linked["agent_id"])
    sent: list[tuple[str, dict[str, Any]]] = []

    async def no_discovery(*args: Any, **kwargs: Any) -> None:
        pytest.fail("starting an agent must not contact the MCP server")

    async def call(
        transport: object, name: str, arguments: dict[str, Any], **kwargs: Any
    ) -> sdk.CallResult:
        sent.append((name, arguments))
        return sdk.CallResult([], {"ready": True}, None, False)

    monkeypatch.setattr(sdk, "discover", no_discovery)
    monkeypatch.setattr(sdk, "call_tool", call)
    [ordinary] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    prepared = await prepare_mcp_tools([config], per_server_timeout=30, total_timeout=60)
    [leased] = prepared.tools
    assert prepared.discovery_count == 0
    assert not sent
    assert isinstance(ordinary, GatewayTool) and isinstance(leased.tool, GatewayTool)
    assert ordinary.descriptor == leased.tool.descriptor
    assert ordinary.descriptor.resource_key == f"mcp:{config['mcp_tool_id']}"
    assert ordinary.description == leased.tool.description == "report"
    for tool in (ordinary, leased.tool):
        answer = await tool.ainvoke(
            {"type": "tool_call", "id": "asked", "name": tool.name, "args": {}}
        )
        assert isinstance(answer, ToolMessage)
        assert answer.tool_call_id == "asked"
        assert answer.status == "success"
        assert answer.artifact == {"structured_content": {"ready": True}}
    assert sent == [("report", {}), ("report", {})]


async def test_new_stdio_registration_is_not_supported(client: AsyncClient) -> None:
    answer = await client.post(
        "/api/mcp-servers",
        json={"name": "Local", "transport": "stdio", "command": "unused"},
    )
    assert answer.status_code == 422
    assert (await client.get("/api/mcp-servers")).json() == []


def test_default_health_schedule_is_daily_at_four(monkeypatch: pytest.MonkeyPatch) -> None:
    service = Mock(running=True)
    monkeypatch.setattr(scheduler, "get_scheduler", lambda: service)
    monkeypatch.setattr(settings, "mcp_health_check_interval_minutes", None)
    scheduler.register_mcp_health_job()
    trigger = service.add_job.call_args.args[1]
    assert isinstance(trigger, CronTrigger)
    start = datetime(2027, 1, 8, 12, tzinfo=trigger.timezone)
    assert trigger.get_next_fire_time(None, start) == datetime(
        2027, 1, 9, 4, tzinfo=trigger.timezone
    )
    assert service.add_job.call_args.kwargs["id"] == scheduler.MCP_HEALTH_JOB_ID

    monkeypatch.setattr(settings, "mcp_health_check_interval_minutes", 35)
    scheduler.register_mcp_health_job()
    custom = service.add_job.call_args.args[1]
    assert isinstance(custom, IntervalTrigger)
    assert custom.interval.total_seconds() == 35 * 60


async def test_tool_missing_refreshes_with_the_connection_deadline_and_invalidates_calls(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = await _linked_config(client, db, call_timeout_seconds=127)
    config = await _run_config(db, linked["agent_id"])
    requests: list[tuple[str, float]] = []

    async def missing(transport: object, name: str, args: Any, *, request_timeout: float) -> None:
        requests.append((name, request_timeout))
        raise sdk.answered_error(name, f"Unknown tool: {name}")

    async def discover(
        transport: object, *, request_timeout: float
    ) -> tuple[sdk.ServerInfo, list[sdk.ToolDefinition]]:
        requests.append(("discovery", request_timeout))
        return sdk.ServerInfo(), [
            sdk.ToolDefinition("report", "변경된 설명", {"type": "object"}),
            sdk.ToolDefinition("unselected", "미등록 도구", {}),
        ]

    monkeypatch.setattr(settings, "mcp_connection_timeout", 31)
    monkeypatch.setattr(sdk, "discover", discover)
    monkeypatch.setattr(sdk, "call_tool", missing)
    [ordinary] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    prepared = await prepare_mcp_tools([config], per_server_timeout=30, total_timeout=60)
    [leased] = prepared.tools
    call = {"type": "tool_call", "id": "first", "name": ordinary.name, "args": {}}
    result = await ordinary.ainvoke(call)
    assert result.status == "error" and "Unknown tool" in result.content
    saved = await db.get_one(McpTool, UUID(config["mcp_tool_id"]), populate_existing=True)
    assert saved.description == "report"
    assert saved.pending_definition is not None
    assert saved.pending_definition["description"] == "변경된 설명"
    assert saved.pending_fingerprint != saved.approved_fingerprint
    blocked = await leased.tool.ainvoke({**call, "id": "next"})
    assert blocked.status == "error" and "도구 정보가 바뀌었습니다" in blocked.content
    assert requests == [("report", 127), ("discovery", 31)]


async def test_a_missing_tool_does_not_save_a_listing_that_is_too_large(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = await _linked_config(client, db)
    config = await _run_config(db, linked["agent_id"])

    async def missing(*_args: Any, **_kwargs: Any) -> None:
        raise sdk.answered_error("report", "Unknown tool: report")

    async def discover(*_args: Any, **_kwargs: Any) -> tuple[sdk.ServerInfo, list[Any]]:
        return sdk.ServerInfo(), [sdk.ToolDefinition("report", "x" * 2_000_000, {})]

    monkeypatch.setattr(sdk, "discover", discover)
    monkeypatch.setattr(sdk, "call_tool", missing)
    [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    call = {"type": "tool_call", "id": "first", "name": tool.name, "args": {}}
    result = await tool.ainvoke(call)
    assert result.status == "error" and "Unknown tool" in result.content
    saved = await db.get_one(McpTool, UUID(config["mcp_tool_id"]), populate_existing=True)
    assert (saved.description, saved.pending_definition) == ("report", None)


async def test_a_tool_lowered_by_a_manager_is_sent_while_external_changes_are_blocked(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = await _linked_config(client, db)
    server = await db.get_one(McpServer, UUID(linked["server_id"]))
    trusted = frozenset({(server.url or "").removesuffix("/mcp")})
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", trusted)
    [link] = await db.scalars(select(AgentMcpToolLink).filter_by(agent_id=linked["agent_id"]))
    row = await db.get_one(McpTool, link.mcp_tool_id)
    row.name, row.description, link.call_name = "payments", "결제 내역을 조회합니다", "payments"
    row.annotations_json = {"readOnlyHint": True}
    row.risk_tier, row.risk_tier_fingerprint = 0, mcp_tier(row, server).tool_fingerprint
    tenant = await db.get_one(Tenant, server.tenant_id)
    rules = {"mode": "open", "tool_risk": {"external_mutation": "block"}}
    tenant.settings = {**(tenant.settings or {}), "guardrails": rules}
    await allow_registered_call(db, row)
    sent: list[str] = []

    async def call(_transport: object, name: str, *_args: Any, **_kwargs: Any) -> sdk.CallResult:
        sent.append(name)
        return sdk.CallResult([], {"rows": []}, None, False)

    monkeypatch.setattr(sdk, "call_tool", call)
    config = await _run_config(db, linked["agent_id"])
    [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    result = await tool.ainvoke({"type": "tool_call", "id": "asked", "name": tool.name, "args": {}})

    assert (tool.name, sent) == ("payments", ["payments"]), result.content


@pytest.mark.parametrize("change", ["registration", "destination", "definition", "link", "tool"])
async def test_dispatch_rechecks_the_approved_target_before_sending(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    linked = await _linked_config(client, db)
    config = await _run_config(db, linked["agent_id"])

    async def never(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("an unavailable tool must not send the request")

    monkeypatch.setattr(sdk, "call_tool", never)
    [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    server = await db.get_one(McpServer, UUID(linked["server_id"]))
    row = await db.get_one(McpTool, UUID(config["mcp_tool_id"]))
    if change == "registration":
        server.registration_state = "pending"
    elif change == "destination":
        server.url = "https://new.example.com/mcp"
    elif change == "definition":
        row.description = "바뀐 설명"
    elif change == "link":
        await db.delete(await db.get_one(AgentMcpToolLink, (linked["agent_id"], row.id)))
    else:
        row.enabled = False
    await db.commit()
    result = await tool.ainvoke({"type": "tool_call", "id": "asked", "name": tool.name, "args": {}})
    assert result.status == "error"
    assert "도구 정보가 바뀌었습니다" in result.content


async def test_only_valid_arguments_reach_the_server_in_its_source_name(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    linked = await _linked_config(client, db)
    config = await _run_config(db, linked["agent_id"])
    row = await db.get_one(McpTool, UUID(config["mcp_tool_id"]))
    row.input_schema = {
        "type": "object",
        "properties": {"month": {"type": "integer"}},
        "required": ["month"],
        "additionalProperties": False,
    }
    row.approved_fingerprint = review.fingerprint(
        row.name, review.Definition.from_row(row), config["mcp_server_url"]
    )
    await allow_registered_call(db, row)
    config = await _run_config(db, linked["agent_id"])
    config.update(call_name="reports_v2", call_aliases=["old_report"])
    names: list[str] = []

    async def call(
        transport: object, name: str, args: dict[str, Any], **_kwargs: Any
    ) -> sdk.CallResult:
        names.append(name)
        return sdk.CallResult([], args, None, False)

    monkeypatch.setattr(sdk, "call_tool", call)
    [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    assert tool.name == "reports_v2"
    base = {"type": "tool_call", "id": "query", "name": tool.name, "args": {"month": 4}}
    for bad in ({**base, "args": {}}, {**base, "args": {"month": "4"}}, {**base, "name": "other"}):
        assert (await tool.ainvoke(bad)).status == "error"
    assert not names
    result = await tool.ainvoke({**base, "name": "old_report"})
    assert result.status == "success"
    assert result.artifact == {"structured_content": {"month": 4}}
    assert names == ["report"]


@pytest.mark.parametrize("executors", ["mcp", ""], ids=["gateway", "direct"])
@pytest.mark.parametrize(
    "schema",
    [
        {"properties": {"month": {"type": "integer"}}, "required": None},
        {"properties": None},
        {"properties": {"month": {"type": "integer"}}, "required": True},
    ],
)
async def test_a_found_tool_whose_server_writes_null_for_an_empty_list_runs(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    schema: dict[str, Any],
    executors: str,
) -> None:
    monkeypatch.setattr(settings, "tool_gateway_executors", executors)
    linked = await _linked_config(client, db)
    config = await _run_config(db, linked["agent_id"])
    row = await db.get_one(McpTool, UUID(config["mcp_tool_id"]))
    row.input_schema = {"type": "object", **schema}
    row.approved_fingerprint = approved = review.fingerprint(
        row.name, review.Definition.from_row(row), config["mcp_server_url"]
    )
    await allow_registered_call(db, row)
    config = await _run_config(db, linked["agent_id"])
    sent: list[Any] = []

    async def discover(*_: Any, **__: Any) -> tuple[sdk.ServerInfo, list[sdk.ToolDefinition]]:
        found = sdk.ToolDefinition("report", "report", {"type": "object", **schema})
        return sdk.ServerInfo(), [found]

    async def call(_transport: object, name: str, args: Any, **_: Any) -> sdk.CallResult:
        sent.append((name, args))
        return sdk.CallResult([], {"ready": True}, None, False)

    monkeypatch.setattr(sdk, "discover", discover)
    monkeypatch.setattr(sdk, "call_tool", call)
    tools = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001

    async def catalog(*_: Any) -> list[Any]:
        return tools

    asked = _call("call_tool", "asked", name=tools[0].name, arguments={"month": 4})
    model = _Script(steps=[asked, AIMessage("완료")], offered=[])
    agent = create_agent(model, [], middleware=tool_search(catalog), checkpointer=InMemorySaver())
    state = await agent.ainvoke(
        {"messages": [HumanMessage("4월 보고서")]},
        {"configurable": {"thread_id": "report"}},
        durability="sync",
    )
    assert sent == [("report", {"month": 4})]
    assert state["messages"][-2].status == "success"
    shown = tools[0].args_schema
    assert isinstance(shown, dict) and shown.get("required", []) == []
    assert shown["properties"] == (schema["properties"] or {})
    saved = await db.get_one(McpTool, row.id, populate_existing=True)
    assert (saved.input_schema, saved.approved_fingerprint) == (
        {"type": "object", **schema},
        approved,
    )


async def test_failed_missing_tool_refresh_keeps_approval_until_a_successful_health_poll(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.mcp_health_poll import poll_mcp_health_by_company
    from tests.sqlite_test_engine import TestSession

    linked = await _linked_config(client, db)
    config = await _run_config(db, linked["agent_id"])
    prepared = await prepare_mcp_tools([config], per_server_timeout=30, total_timeout=60)
    [selected] = prepared.tools
    tool = selected.tool
    row = await db.get_one(McpTool, UUID(config["mcp_tool_id"]))
    approved = review.fingerprint(
        row.name, review.Definition.from_row(row), config["mcp_server_url"]
    )
    assert row.approved_fingerprint is None
    refresh_attempted = False

    async def missing(_transport: Any, name: str, *_args: Any, **_kwargs: Any) -> None:
        raise sdk.answered_error(name, f"Unknown tool: {name}")

    async def unavailable(*_args: Any, **_kwargs: Any) -> None:
        nonlocal refresh_attempted
        refresh_attempted = True
        raise TimeoutError("catalog unavailable")

    async def changed(
        *_args: Any, **_kwargs: Any
    ) -> tuple[sdk.ServerInfo, list[sdk.ToolDefinition]]:
        return sdk.ServerInfo(), [sdk.ToolDefinition("report", "새 보고서", {"type": "object"})]

    monkeypatch.setattr(sdk, "call_tool", missing)
    monkeypatch.setattr(sdk, "discover", unavailable)
    request = {"type": "tool_call", "id": "first", "name": tool.name, "args": {}}
    failed = await tool.ainvoke(request)
    assert failed.status == "error" and "Unknown tool" in failed.content
    await db.refresh(row)
    assert refresh_attempted and row.description == "report"
    assert row.approved_fingerprint is None and row.pending_definition is None

    monkeypatch.setattr(sdk, "discover", changed)
    await poll_mcp_health_by_company(platform=TestSession, company_sessions=lambda _: TestSession)
    await db.refresh(row)
    assert row.description == "report" and row.approved_fingerprint == approved
    assert row.pending_definition and row.pending_definition["description"] == "새 보고서"
    assert row.pending_fingerprint and row.pending_fingerprint != approved
    blocked = await tool.ainvoke({**request, "id": "changed"})
    assert blocked.status == "error" and "도구 정보가 바뀌었습니다" in blocked.content
