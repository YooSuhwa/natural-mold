from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from langchain_core.messages import ToolMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import tool_factory
from app.models.agent_workflow import AgentWorkflowLink
from app.models.emergency_stop import EmergencyStop
from app.models.organization import Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.tool import AgentToolLink, Tool
from app.models.workflow import WorkflowRun
from app.tools.domain import ToolRunContext
from app.tools.registry import registry
from app.workflows import chat_tool
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, seed_agent
from tests.sqlite_test_engine import TestSession
from tests.workflow_fixtures import inquiry_workflow


def _stop() -> EmergencyStop:
    return EmergencyStop(
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        scope_type="user",
        scope_id=TEST_USER_ID,
        reason="테스트 중지",
        stopped_by=TEST_USER_ID,
        stopped_at=datetime.now(UTC),
    )


def _block(key: str) -> ResourcePolicy:
    return ResourcePolicy(tenant_id=TEST_TENANT_ID, resource_key=key, enabled=False)


async def _registered(db: AsyncSession) -> tuple[Tool, uuid.UUID]:
    _, _, agent = await seed_agent(db)
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="inventory",
        parameters={"method": "GET", "url": "https://inventory.example.test/count"},
    )
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
    await db.commit()
    return tool, agent.id


def _config(tool: Tool, agent_id: uuid.UUID) -> dict[str, Any]:
    return {
        "definition_key": tool.definition_key,
        "tenant_id": str(TEST_TENANT_ID),
        "org_id": str(TEST_ORG_ID),
        "user_id": str(TEST_USER_ID),
        "agent_id": str(agent_id),
        "tool_id": str(tool.id),
        "name": tool.name,
        "parameters": tool.parameters,
    }


@pytest.mark.parametrize("change", ["disabled", "withdrawn", "stopped", "blocked"])
async def test_trial_run_observes_the_latest_policy(
    db: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    tool, _ = await _registered(db)
    sent: list[str] = []

    async def invoke(ctx: ToolRunContext) -> dict[str, Any]:
        sent.append(ctx.parameters["url"])
        return {"http_status": 200, "body": {"count": 7}}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    if change == "disabled":
        tool.enabled = False
    elif change == "withdrawn":
        tool.registration_state = "pending"
    elif change == "stopped":
        db.add(_stop())
    else:
        db.add(_block(f"tool:{tool.id}"))
    await db.commit()
    response = await client.post(f"/api/tools/{tool.id}/run")
    assert response.status_code == 200, response.text
    assert response.json()["success"] is False and response.json()["error"]
    assert not sent
    await db.refresh(tool)
    assert tool.last_used_at is None


async def test_trial_http_error_is_not_a_success(
    db: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool, _ = await _registered(db)

    async def unavailable(ctx: ToolRunContext) -> dict[str, Any]:
        return {"http_status": 503, "body": "점검 중"}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", unavailable)
    response = await client.post(f"/api/tools/{tool.id}/run")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["success"] is False and body["http_status"] == 503
    assert "503" in body["error"]
    await db.refresh(tool)
    assert tool.last_used_at is None


@pytest.mark.parametrize("change", ["policy", "deleted", "detached", "stop"])
async def test_chat_rechecks_the_saved_tool_before_the_request(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    tool, agent_id = await _registered(db)
    sent: list[str] = []

    async def invoke(ctx: ToolRunContext) -> dict[str, Any]:
        sent.append(ctx.parameters["url"])
        return {"http_status": 200, "body": "count"}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    selected = tool_factory.create_tool_for_runtime(_config(tool, agent_id))
    assert selected
    if change == "policy":
        db.add(_block(f"tool:{tool.id}"))
    elif change == "deleted":
        await db.delete(tool)
    elif change == "detached":
        await db.delete(await db.get_one(AgentToolLink, (agent_id, tool.id)))
    else:
        db.add(_stop())
    await db.commit()
    message = await selected.ainvoke(
        {"type": "tool_call", "name": selected.name, "args": {}, "id": "inventory-1"}
    )
    assert isinstance(message, ToolMessage)
    assert message.status == "error" and message.tool_call_id == "inventory-1"
    assert not sent


@pytest.mark.parametrize(
    ("name", "says", "sends"),
    [
        ("payments", "뉴스를 검색합니다", True),
        ("share prices", "Searches the news", True),
        ("news", "뉴스를 검색합니다", True),
        ("news", "구독자에게 뉴스를 발송합니다", False),
    ],
)
async def test_a_block_on_external_changes_reads_the_tier_and_not_the_name(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, name: str, says: str, sends: bool
) -> None:
    tool, agent_id = await _registered(db)
    tool.name, tool.description = name, says
    tool.definition_key, tool.parameters = "naver_search_news", {}
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    rules = {"mode": "open", "tool_risk": {"external_mutation": "block"}}
    tenant.settings = {**(tenant.settings or {}), "guardrails": rules}
    await db.commit()
    sent: list[str] = []

    async def invoke(ctx: ToolRunContext) -> dict[str, Any]:
        sent.append(ctx.parameters["query"])
        return {"items": []}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    selected = tool_factory.create_tool_for_runtime(_config(tool, agent_id))
    assert selected
    message = await selected.ainvoke(
        {"type": "tool_call", "name": selected.name, "args": {"query": "환율"}, "id": "news-1"}
    )
    assert sent == (["환율"] if sends else []), message.content


async def test_web_search_reads_the_policy_only_when_called(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain_community.utilities.duckduckgo_search import DuckDuckGoSearchAPIWrapper

    tool, agent_id = await _registered(db)
    tool.definition_key = "builtin:web_search"
    await db.commit()
    sent: list[str] = []

    def results(self: Any, query: str, *_args: Any) -> list[dict[str, str]]:
        sent.append(query)
        return [{"title": "일기 예보", "link": "https://weather.example.test"}]

    monkeypatch.setattr(DuckDuckGoSearchAPIWrapper, "results", results)
    selected = tool_factory.create_tool_for_runtime(_config(tool, agent_id))
    assert selected
    policy = _block("builtin:web_search")
    db.add(policy)
    await db.commit()
    request = {"type": "tool_call", "id": "s1", "name": selected.name, "args": {"query": "날씨"}}
    blocked = await selected.ainvoke(request)
    assert blocked.status == "error" and not sent
    policy.enabled = True
    await db.commit()
    permitted = await selected.ainvoke({**request, "id": "s2"})
    assert permitted.status == "success" and "날씨" in sent


@pytest.mark.parametrize("change", ["stop", "disabled", "detached"])
async def test_the_workflow_tool_rechecks_permission_before_start(
    db: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    monkeypatch.setattr("app.database.async_session", TestSession)
    _, _, agent = await seed_agent(db)
    await db.commit()
    created = (await client.post("/api/workflows", json={"name": "재고 확인"})).json()
    path = f"/api/workflows/{created['id']}"
    saved = await client.put(
        f"{path}/draft", json={"revision": 1, "definition": inquiry_workflow(str(agent.id))}
    )
    published = await client.post(
        f"{path}/publish", json={"revision": saved.json()["draft_revision"]}
    )
    assert published.status_code == 201, published.text
    context = unit_context(TEST_USER_ID)
    await chat_tool.set_links(db, context, agent.id, [uuid.UUID(created["id"])])
    await db.commit()
    (spec,) = await chat_tool.specs_for_agent(db, context, agent.id)
    workflow = chat_tool.build_tool(
        spec, context, conversation_id=uuid.uuid4(), conversation_run_id=uuid.uuid4()
    )
    if change == "stop":
        db.add(_stop())
    elif change == "disabled":
        db.add(_block(f"builtin:{workflow.name}"))
    else:
        await db.delete(await db.get_one(AgentWorkflowLink, (agent.id, spec.workflow_id)))
    await db.commit()
    result = await workflow.ainvoke(
        {"type": "tool_call", "id": "w1", "name": workflow.name, "args": {"inquiry": "확인"}}
    )
    assert result.status == "error"
    assert await db.scalar(select(WorkflowRun.id)) is None


async def test_workflow_step_uses_the_same_builtin_policy(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from langchain_community.utilities.duckduckgo_search import DuckDuckGoSearchAPIWrapper

    from app.workflows.definition import ToolNode
    from app.workflows.node_steps import run_tool_node

    await seed_agent(db)
    policy = _block("builtin:web_search")
    db.add(policy)
    await db.commit()
    sent: list[str] = []

    def results(self: Any, query: str, *_args: Any) -> list[dict[str, str]]:
        sent.append(query)
        return [{"title": "가상 일기 예보", "link": "https://weather.example.test"}]

    monkeypatch.setattr(DuckDuckGoSearchAPIWrapper, "results", results)
    node = ToolNode.model_validate(
        {"id": "find", "type": "tool", "tool": "web_search", "args": {"query": [{"text": "날씨"}]}}
    )
    context = unit_context(TEST_USER_ID)
    refused = await run_tool_node(
        node, {}, context=context, run_id=uuid.uuid4(), step_id=uuid.uuid4()
    )
    assert refused.status == "failed" and not sent
    policy.enabled = True
    await db.commit()
    allowed = await run_tool_node(
        node, {}, context=context, run_id=uuid.uuid4(), step_id=uuid.uuid4()
    )
    assert allowed.status == "completed" and "날씨" in sent
    assert allowed.output and "가상 일기 예보" in allowed.output["result"]


async def test_stopped_trial_does_not_resolve_an_account(
    db: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.tools import runner

    tool, _ = await _registered(db)
    db.add(_stop())
    await db.commit()
    resolved: list[uuid.UUID] = []

    async def observe(_db: Any, row: Tool, _scope: Any) -> None:
        resolved.append(row.id)

    monkeypatch.setattr(runner, "_load_credential", observe)
    response = await client.post(f"/api/tools/{tool.id}/run")
    assert response.status_code == 200 and not response.json()["success"]
    assert not resolved


async def test_builtin_trial_obeys_both_the_instance_and_catalog_policy(
    db: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool, _ = await _registered(db)
    tool.definition_key = "builtin:web_scraper"
    policy = _block("builtin:web_scraper")
    db.add(policy)
    await db.commit()
    sent: list[str] = []

    async def page(ctx: ToolRunContext) -> str:
        sent.append(ctx.parameters["url"])
        return "재고 7개"

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", page)
    path = f"/api/tools/{tool.id}/run"
    denied = await client.post(path)
    assert denied.status_code == 200 and not denied.json()["success"]
    assert not sent
    policy.enabled = True
    blocked = _block(f"tool:{tool.id}")
    db.add(blocked)
    await db.commit()
    denied = await client.post(path)
    assert denied.status_code == 200 and not denied.json()["success"]
    assert not sent
    blocked.enabled = True
    await db.commit()
    allowed = await client.post(path)
    assert allowed.status_code == 200 and allowed.json()["result"] == "재고 7개"
    assert tool.parameters and tool.parameters["url"] in sent


async def test_a_saved_definition_pin_stops_an_old_destination(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.authz.tool_definitions import DefinitionPin
    from tests.tool_gateway.dispatch_policy import allow_registered_call

    tool, agent_id = await _registered(db)
    await allow_registered_call(db, tool)
    sent: list[str] = []

    async def invoke(ctx: ToolRunContext) -> dict[str, Any]:
        sent.append(ctx.parameters["url"])
        return {"http_status": 200, "body": "ready"}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    pin = DefinitionPin.function(TEST_TENANT_ID, tool, False)
    selected = tool_factory.create_tool_for_runtime({**_config(tool, agent_id), **pin.fields()})
    assert selected
    request = {"type": "tool_call", "name": selected.name, "args": {}, "id": "current"}
    permitted = await selected.ainvoke(request)
    assert permitted.status == "success" and sent, permitted.content
    sent.clear()
    tool.parameters = {"method": "GET", "url": "https://inventory.example.test/updated"}
    await db.commit()
    denied = await selected.ainvoke({**request, "id": "stale"})
    assert denied.status == "error" and not sent


async def test_page_text_does_not_control_the_execution_outcome(
    db: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    tool, _ = await _registered(db)
    tool.definition_key = "builtin:web_scraper"
    await db.commit()

    async def page(_ctx: ToolRunContext) -> str:
        return "Error: 허용되지 않는 주소에 관한 문서"

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", page)
    response = await client.post(f"/api/tools/{tool.id}/run")
    assert response.status_code == 200
    assert response.json()["success"] and response.json()["result"].startswith("Error:")


@pytest.mark.parametrize("kind", ["http", "builtin", "workflow"])
async def test_retired_executor_setting_cannot_restore_direct_execution(
    monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    from app.config import settings
    from app.tool_gateway.langchain import GatewayTool

    def tools() -> dict[str, Any]:
        return {
            "http": tool_factory.create_tool_for_runtime({"definition_key": "http_request"}),
            "builtin": tool_factory.create_builtin_tool("builtin:web_search"),
            "workflow": chat_tool.build_tool(
                chat_tool.WorkflowToolSpec(uuid.uuid4(), "일정", None, []),
                unit_context(TEST_USER_ID),
                conversation_id=uuid.uuid4(),
                conversation_run_id=uuid.uuid4(),
            ),
        }

    assert all(isinstance(tool, GatewayTool) for tool in tools().values())
    monkeypatch.setenv("TOOL_GATEWAY_EXECUTORS", kind)
    assert not hasattr(type(settings)(), "tool_gateway_executors")
    for key, selected in tools().items():
        assert isinstance(selected, GatewayTool)
        assert selected.descriptor.executor == key


async def test_trial_recovers_only_after_the_policy_can_be_checked(
    db: AsyncSession, client: httpx.AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.tool_gateway import availability

    tool, _ = await _registered(db)
    route = f"/api/tools/{tool.id}/run"
    sent: list[str] = []

    async def unavailable(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("policy unavailable")

    async def invoke(ctx: ToolRunContext) -> dict[str, Any]:
        sent.append(ctx.parameters["url"])
        return {"http_status": 200, "body": {"count": 7}}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    with monkeypatch.context() as outage:
        outage.setattr(availability, "tool_risk_from_settings", unavailable)
        refused = await client.post(route)
    assert refused.status_code == 200 and not refused.json()["success"]
    assert "확인하지 못해" in refused.json()["error"]
    await db.refresh(tool)
    assert not sent and tool.last_used_at is None
    recovered = await client.post(route)
    assert recovered.status_code == 200 and recovered.json()["success"], recovered.text
    assert recovered.json()["result"]["body"] == {"count": 7}
    await db.refresh(tool)
    assert tool.last_used_at and "https://inventory.example.test/count" in sent
