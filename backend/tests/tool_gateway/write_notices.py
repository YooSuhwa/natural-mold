"""Exercise the native tool stream and its public, persisted and protected projections."""

from __future__ import annotations

import json
from typing import Any
from uuid import uuid4

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolCallTransformer, ToolNode

from app.agent_runtime.ag_ui_v1_calls import PUBLIC_TOOL_FAILURE, PublicToolCalls
from app.agent_runtime.langgraph_event_projection import project_stable_event
from app.agent_runtime.langgraph_protocol_adapter import adapt_v3_protocol_event
from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.conversation_gate.native_fields import protect_native_fields
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.publication_children import PublicationChildren
from app.services.ag_ui_snapshot_projection import AgUiRunSnapshot

NOTICE = "요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요."


async def stream_failure(
    tool: BaseTool, kind: str | None, *, arguments: dict[str, Any] | None = None
) -> ToolMessage:
    proposed = AIMessage(
        "", tool_calls=[{"name": tool.name, "args": arguments or {}, "id": "submit"}]
    )
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode([tool]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    agent = graph.compile(checkpointer=InMemorySaver(), transformers=[ToolCallTransformer])
    config: RunnableConfig = {"configurable": {"thread_id": "thread"}, "tags": ["application"]}
    stream = await agent.astream_events(
        {"messages": [proposed]}, config=config, version="v3", durability="sync"
    )
    records = [
        adapt_v3_protocol_event(part, run_id="resumed", thread_id="thread")
        async for part in stream
        if part["method"] == "tools"
    ]
    state = await agent.aget_state(config)
    answer = state.values["messages"][-1]
    assert isinstance(answer, ToolMessage)
    assert answer.status == "error" and answer.tool_call_id == "submit"
    await check_notice(proposed, records, kind)
    return answer


async def check_notice(
    proposed: AIMessage,
    records: list[StoredProtocolEvent],
    kind: str | None,
    *,
    target_name: str | None = None,
) -> None:
    pending = PublicToolCalls("first", lambda *_: True)
    pending.message(proposed.model_dump(), owner=None, parent_id="ask", event_id="proposed")
    approved = pending.public_id(None, "submit")
    assert approved
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce", surface="web_chat")
    stable = [project_stable_event(record, next_seq=i) for i, record in enumerate(records, 1)]
    for protected in (False, True):
        resumed = PublicToolCalls(
            "resumed", lambda *_: True, tool_continuations=pending.unresolved_tool_calls
        )
        frames: list[dict[str, Any]] = []
        publication = PublicationChildren(policy)
        for pair in stable:
            restored = json.loads(json.dumps(pair.persistable_event))
            events = (
                await protect_native_fields(restored, policy) if protected else [pair.wire_event]
            )
            for event in events:
                for frame in resumed.tool(event["data"], owner=None, event_id=event["id"]):
                    item = frame.model_dump(by_alias=True, mode="json", exclude_none=True)
                    frames.extend(await publication.project(item) if protected else [item])
        (start,) = [row for row in frames if row["type"] == "TOOL_CALL_START"]
        (result,) = [row for row in frames if row["type"] == "TOOL_CALL_RESULT"]
        assert start["toolCallId"] == result["toolCallId"] == approved
        assert start["toolCallName"] == (target_name or proposed.tool_calls[0]["name"])
        expected = NOTICE if kind else "" if protected else PUBLIC_TOOL_FAILURE
        assert result["content"] == expected, (protected, kind, result["content"])
        assert result["metadata"]["moldy"]["isError"] is True
        assert result["metadata"]["moldy"].get("writeFailure") == kind
        assert "private-detail" not in json.dumps(frames)
        assert not resumed.unresolved_tool_calls
        snapshot = AgUiRunSnapshot()
        for row in frames:
            snapshot.apply(row)
        (restored_result,) = [row for row in snapshot.messages() if row["role"] == "tool"]
        assert restored_result["content"] == result["content"]
        if kind:
            assert restored_result["metadata"] == result["metadata"]
