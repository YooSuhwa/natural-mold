"""A searched tool reports the failed write under the name the user approved."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from langchain.agents import create_agent
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command

from app.agent_runtime.langgraph_protocol_adapter import adapt_v3_protocol_event
from app.agent_runtime.runtime.connection_guard_order import (
    ApprovalStepSlot,
    GuardedApprovalMiddleware,
)
from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.tool_gateway.langchain import GatewayTool
from app.tool_gateway.search import tool_search
from tests.test_tool_failures import _http_tool
from tests.tool_gateway.test_tool_search import _call, _Script
from tests.tool_gateway.write_notices import check_notice


@pytest.mark.parametrize("decision", ["approve", "reject"])
async def test_found_write_waits_for_consent_and_restores_one_result_under_its_real_name(
    monkeypatch: pytest.MonkeyPatch, decision: str
) -> None:
    received: list[str] = []

    def submit(request: httpx.Request) -> httpx.Response:
        received.append(request.method)
        raise httpx.RemoteProtocolError("private-detail", request=request)

    tool = _http_tool(monkeypatch, submit, "POST")
    assert isinstance(tool, GatewayTool)

    async def catalog(_state: Any, _runtime: Any) -> list[BaseTool]:
        return [tool]

    proposed = _call("call_tool", "submit", name=tool.name, arguments={})
    model = _Script(
        steps=[
            _call("tool_search", "lookup", query=tool.name),
            proposed,
            AIMessage("확인했습니다."),
        ],
        offered=[],
    )
    graph = create_agent(
        model,
        tools=[],
        checkpointer=InMemorySaver(),
        middleware=[
            GuardedApprovalMiddleware(
                interrupt_on={tool.name: {"allowed_decisions": ["approve", "reject"]}}
            ),
            ApprovalStepSlot(),
            *tool_search(catalog),
        ],
    )
    config: RunnableConfig = {"configurable": {"thread_id": "order"}}
    state = await graph.ainvoke(
        {"messages": [HumanMessage("주문을 등록해 주세요.")]}, config=config, durability="sync"
    )
    [asked] = state["__interrupt__"]
    [card] = asked.value["action_requests"]
    assert card["name"] == tool.name and card["args"] == {}
    assert not received
    stream = await graph.astream_events(
        Command(resume={"decisions": [{"type": decision}]}),
        config=config,
        version="v3",
        durability="sync",
    )
    records = [
        adapt_v3_protocol_event(part, run_id="resumed", thread_id="order")
        async for part in stream
        if part["method"] == "tools"
    ]
    restored = await graph.aget_state(config)
    [answer] = [
        m
        for m in restored.values["messages"]
        if isinstance(m, ToolMessage) and m.tool_call_id == "submit"
    ]
    if decision == "reject":
        assert received == [] and MAY_HAVE_RUN not in answer.content
        return
    assert received == ["POST"] and answer.status == "error" and MAY_HAVE_RUN in answer.content
    await check_notice(proposed, records, "disconnected", target_name=tool.name)
