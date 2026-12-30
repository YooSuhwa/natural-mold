"""Only an unanswered write classified by the runtime can publish a check-first notice."""

import json
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import httpx
import pytest
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.prebuilt import ToolCallTransformer, ToolNode

from app.agent_runtime.ag_ui_v1 import AgUiV1Projector
from app.agent_runtime.ag_ui_v1_calls import PUBLIC_TOOL_FAILURE, PublicToolCalls
from app.agent_runtime.ag_ui_v1_entities import PublicChatEntities
from app.agent_runtime.langgraph_event_projection import project_stable_event
from app.agent_runtime.langgraph_protocol_adapter import (
    adapt_stream_mode_chunk,
    adapt_v3_protocol_event,
)
from app.agent_runtime.legacy_event_projection import project_protocol_event_to_legacy
from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.agent_runtime.protocol_redaction import REDACTED_MEMORY_FIELD
from app.agent_runtime.tool_failures import MAY_HAVE_RUN, http_answer_failed, http_call_failed
from app.agent_runtime.write_failure import NOT_STARTED_NOTICE, WriteFailureText
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence, run_fence_scope
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.conversation_gate.native_fields import protect_native_fields
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.publication_children import PublicationChildren
from app.guardrails.middleware import Guard, GuardrailMiddleware
from app.guardrails.rules import BUILTIN_TEMPLATES
from app.guardrails.stream import GuardrailStreamTransformer
from app.mcp.sdk import ToolAnsweredError
from app.models.message_event import MessageEvent
from app.services.ag_ui_snapshot_projection import AgUiRunSnapshot
from app.services.share_public_view import _public_share_trace

NOTICE = "요청이 처리됐을 수 있습니다. 다시 보내기 전에 결과를 확인해 주세요."


class _Errors(AsyncCallbackHandler):
    def __init__(self) -> None:
        self.messages: list[str] = []

    async def on_tool_error(self, error: BaseException, **_kwargs: Any) -> None:
        self.messages.append(str(error))


def _project(
    message: str,
    *,
    tool: str = "apply",
    paired: bool = False,
    as_message: bool = False,
    **extra: Any,
) -> dict[str, Any]:
    first = PublicToolCalls("first", lambda *_: True)
    first.message(
        {"type": "ai", "tool_calls": [{"id": "original", "name": tool, "args": {}}]},
        owner=None,
        parent_id="pending",
        event_id="proposal",
    )
    original = first.public_id(None, "original")
    call = (
        {"type": "tool", "tool_call_id": "original", "content": message, "status": "error", **extra}
        if as_message
        else {"event": "tool-error", "tool_call_id": "original", "message": message, **extra}
    )
    record = adapt_v3_protocol_event(
        {
            "method": "messages" if as_message else "tools",
            "params": {"data": (call, {}) if paired else call},
            "seq": 1,
        },
        run_id="second",
        thread_id="conversation",
    )
    stable = project_stable_event(record, next_seq=2)
    saved = json.loads(json.dumps(stable.persistable_event))
    for event in (stable.wire_event, saved):
        after = PublicChatEntities(
            "second", lambda *_: True, tool_continuations=first.unresolved_tool_calls
        )
        frames = after.project(event, owner=None)
        result = [
            frame.model_dump(by_alias=True, mode="json", exclude_none=True) for frame in frames
        ]
        (answer,) = [frame for frame in result if frame["type"] == "TOOL_CALL_RESULT"]
        assert answer["toolCallId"] == original
        assert answer["metadata"]["moldy"]["isError"] is True
        assert "private-detail" not in json.dumps(answer)
        fold = AgUiRunSnapshot()
        for item in result:
            fold.apply(item)
        (row,) = [row for row in fold.messages() if row["role"] == "tool"]
        assert row["content"] == answer["content"]
        if answer["content"] == NOTICE:
            assert row["metadata"] == answer["metadata"]
        if event is stable.wire_event:
            live = answer
        else:
            assert live == answer
            return answer
    raise AssertionError("Missing saved result")


@pytest.mark.parametrize(
    ("error", "read_only", "outcome"),
    [
        (TimeoutError(), False, "timeout"),
        (httpx.RemoteProtocolError("private-detail"), False, "disconnected"),
        (TimeoutError(), True, None),
        (ToolAnsweredError("private-detail " + MAY_HAVE_RUN), False, None),
    ],
)
async def test_mcp_chat_reveals_no_server_text_and_restores_the_approved_write_notice(
    error: Exception, read_only: bool, outcome: str | None
) -> None:
    async def submit() -> str:
        raise error

    tool = MCPToolWithRetry(
        StructuredTool.from_function(coroutine=submit, name="apply", description="apply"),
        max_retries=1,
        read_only=read_only,
    )
    errors = _Errors()
    message = await tool.ainvoke(
        {"name": "apply", "type": "tool_call", "id": "original", "args": {}},
        config={"callbacks": [errors]},
    )
    assert isinstance(message, ToolMessage) and message.status == "error"
    if outcome:
        assert MAY_HAVE_RUN in message.content
    frame = _project(errors.messages[-1])
    assert frame["content"] == (NOTICE if outcome else PUBLIC_TOOL_FAILURE)
    assert frame["metadata"]["moldy"].get("writeFailure") == outcome


@pytest.mark.parametrize(
    ("method", "failure", "outcome"),
    [
        ("POST", httpx.RemoteProtocolError, "disconnected"),
        ("POST", httpx.ReadTimeout, "timeout"),
        ("POST", httpx.ConnectTimeout, None),
        ("GET", httpx.ReadTimeout, None),
        ("POST", 503, "unconfirmed"),
        ("POST", 408, "unconfirmed"),
        ("POST", 404, None),
        ("GET", 503, None),
    ],
)
def test_http_chat_only_warns_for_writes_that_may_have_reached_the_service(
    method: str, failure: type[httpx.TransportError] | int, outcome: str | None
) -> None:
    request = httpx.Request(method, "https://example.invalid/private-detail")
    error = (
        http_answer_failed("apply", failure, method=method, body="private-detail " + MAY_HAVE_RUN)
        if isinstance(failure, int)
        else http_call_failed("apply", failure("private-detail", request=request))
    )
    frame = _project(str(error))
    assert frame["content"] == (NOTICE if outcome else PUBLIC_TOOL_FAILURE)
    assert frame["metadata"]["moldy"].get("writeFailure") == outcome


@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("as_message", [False, True])
def test_plain_messages_and_caller_fields_cannot_classify_a_write(
    paired: bool, as_message: bool
) -> None:
    for text in (
        NOTICE,
        MAY_HAVE_RUN,
        "private-detail",
        "[MCP Tool Error] apply: " + MAY_HAVE_RUN,
        "recovery_effect_unconfirmed",
        "",
        str(ToolRecoveryBlocked("tool_receipt_conflict")),
    ):
        frame = _project(
            text,
            paired=paired,
            as_message=as_message,
            moldy_write_failure="disconnected",
            moldy_unconfirmed_effect=True,
            metadata={"moldy": {"isError": True, "writeFailure": "timeout"}},
        )
        assert frame["content"] == PUBLIC_TOOL_FAILURE
        assert frame["metadata"] == {"moldy": {"isError": True}}


@pytest.mark.parametrize("name", ["save_user_memory", "propose_memory", "search_memory"])
def test_a_private_result_says_only_that_its_call_did_not_run(name: str) -> None:
    frame = _project(WriteFailureText.from_error("private-detail", "not_started"), tool=name)
    assert frame["content"] == NOT_STARTED_NOTICE
    assert frame["metadata"]["moldy"]["writeFailure"] == "not_started"
    for text in (
        WriteFailureText.from_error("private-detail", "timeout"),
        NOT_STARTED_NOTICE,
        "private-detail",
    ):
        frame = _project(text, tool=name, moldy_write_failure="not_started")
        assert frame["content"] == REDACTED_MEMORY_FIELD
        assert frame["metadata"] == {"moldy": {"isError": True}}


@pytest.mark.parametrize("protocol", ["http", "mcp"])
async def test_a_write_with_a_dispatch_receipt_still_stops_for_manual_confirmation(
    protocol: str,
) -> None:
    fence = RunFence(uuid4(), "worker", 1, uuid4(), OrgContext(uuid4(), uuid4(), uuid4()), uuid4())
    error = httpx.RemoteProtocolError(
        "private-detail", request=httpx.Request("POST", "https://example.invalid/apply")
    )

    async def submit() -> str:
        raise error

    tool = MCPToolWithRetry(
        StructuredTool.from_function(coroutine=submit, name="apply", description="apply")
    )

    async def dispatch() -> None:
        if protocol == "http":
            raise http_call_failed("apply", error)
        await tool.ainvoke({"type": "tool_call", "name": "apply", "id": "original", "args": {}})

    with run_fence_scope(fence), pytest.raises(ToolRecoveryBlocked) as blocked:
        await dispatch()
    assert blocked.value.code == "recovery_effect_unconfirmed"


@pytest.mark.parametrize("protected", [False, True])
@pytest.mark.parametrize("guarded", [False, True])
async def test_stopped_write_keeps_the_approved_call_without_inventing_a_result(
    protected: bool,
    guarded: bool,
) -> None:
    async def submit() -> str:
        raise ToolRecoveryBlocked("recovery_effect_unconfirmed")

    tool = StructuredTool.from_function(coroutine=submit, name="apply", description="apply")
    proposal = AIMessage("", tool_calls=[{"name": tool.name, "args": {}, "id": "original"}])
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode([tool]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    guard = GuardrailMiddleware(Guard(BUILTIN_TEMPLATES["kr-default"], None))
    transformers = guard.transformers if guarded else ()
    agent = graph.compile(
        checkpointer=InMemorySaver(), transformers=[*transformers, ToolCallTransformer]
    )
    config: RunnableConfig = {"configurable": {"thread_id": "thread"}}
    stream = await agent.astream_events(
        {"messages": [proposal]}, config=config, version="v3", durability="sync"
    )
    records = []

    async def consume() -> None:
        async for part in stream:
            if part["method"] == "tools":
                row = adapt_v3_protocol_event(part, run_id="second", thread_id="thread")
                records.append(project_stable_event(row, next_seq=len(records) + 1))

    with pytest.raises(ToolRecoveryBlocked, match="recovery_effect_unconfirmed"):
        await consume()
    assert any(r.wire_event["data"]["event"] == "tool-error" for r in records)
    state = await agent.aget_state(config)
    assert not any(isinstance(item, ToolMessage) for item in state.values["messages"])

    first = PublicToolCalls("first", lambda *_: True)
    first.message(proposal.model_dump(), owner=None, parent_id="pending", event_id="proposal")
    original = first.public_id(None, "original")
    assert original
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce", surface="web_chat")
    for stored in (False, True):
        resumed = AgUiV1Projector(
            thread_id="thread", run_id="second", tool_continuations=first.unresolved_tool_calls
        )
        snapshot = AgUiRunSnapshot()
        for record in records:
            event = (
                json.loads(json.dumps(record.persistable_event)) if stored else record.wire_event
            )
            rows = await protect_native_fields(event, policy) if protected else [event]
            for row in rows:
                for frame in resumed.project(row):
                    public = frame.model_dump(mode="json", by_alias=True, exclude_none=True)
                    assert public["type"] != "TOOL_CALL_RESULT"
                    snapshot.apply(public)
                assert all(
                    old["event"] != "tool_call_result"
                    for old in project_protocol_event_to_legacy(row)
                )
        assert not resumed.unresolved_tool_calls
        (message,) = snapshot.messages()
        assert message["role"] == "assistant"
        calls = message["toolCalls"]
        assert isinstance(calls, list)
        assert [call["id"] for call in calls] == [original]
        assert not resumed.project(
            adapt_stream_mode_chunk(
                ("tools", {"event": "tool-finished", "tool_call_id": "original", "output": "ok"}),
                run_id="second",
                thread_id="thread",
                seq=10,
            )
        )


async def test_guarded_http_503_still_shows_check_first_instead_of_a_stopped_write() -> None:
    error = http_answer_failed("apply", 503, method="POST", body="private-detail")
    data = {"event": "tool-error", "tool_call_id": "original", "message": str(error)}
    guard = GuardrailStreamTransformer(guard=Guard(BUILTIN_TEMPLATES["kr-default"], None))
    await guard.aprocess({"method": "tools", "params": {"data": data}})
    frame = _project(data["message"])
    assert frame["content"] == NOTICE
    assert frame["metadata"]["moldy"]["writeFailure"] == "unconfirmed"


async def _application_tool_events(
    *, artifact: bool, unanswered: bool
) -> tuple[AIMessage, list[StoredProtocolEvent]]:
    async def submit(config: RunnableConfig) -> Any:
        assert "application" in config.get("tags", [])
        if unanswered:
            raise httpx.RemoteProtocolError("private-detail")
        return ("submitted", {"secret": "private-detail"}) if artifact else "submitted"

    inner = StructuredTool.from_function(
        coroutine=submit,
        name="apply",
        description="apply",
        response_format="content_and_artifact" if artifact else "content",
    )
    graph = StateGraph(MessagesState)
    graph.add_node("tools", ToolNode([MCPToolWithRetry(inner, max_retries=1)]))
    graph.add_edge(START, "tools")
    graph.add_edge("tools", END)
    agent = graph.compile(checkpointer=InMemorySaver())
    proposed = AIMessage(
        content="",
        tool_calls=[{"name": "apply", "args": {}, "id": "original", "type": "tool_call"}],
    )
    records = []
    async for part in agent.astream(
        {"messages": [proposed]},
        config={"configurable": {"thread_id": "thread"}, "tags": ["application"]},
        version="v2",
        stream_mode="tools",
        durability="sync",
    ):
        records.append(
            adapt_stream_mode_chunk(
                ("tools", part["data"]), run_id="second", thread_id="thread", seq=len(records) + 1
            )
        )
    return proposed, records


@pytest.mark.parametrize("artifact", [False, True])
@pytest.mark.parametrize("unanswered", [False, True])
async def test_resumed_mcp_only_reports_the_approved_call(artifact: bool, unanswered: bool) -> None:
    proposed, records = await _application_tool_events(artifact=artifact, unanswered=unanswered)
    pending = PublicToolCalls("first", lambda *_: True)
    pending.message(proposed.model_dump(), owner=None, parent_id="ask", event_id="pending")
    approved = pending.public_id(None, "original")
    assert approved
    resumed = PublicToolCalls(
        "second", lambda *_: True, tool_continuations=pending.unresolved_tool_calls
    )
    frames = [
        event.model_dump(by_alias=True, mode="json", exclude_none=True)
        for record in records
        for event in resumed.tool(record["data"], owner=None, event_id=record["id"])
    ]
    (start,) = [row for row in frames if row["type"] == "TOOL_CALL_START"]
    (result,) = [row for row in frames if row["type"] == "TOOL_CALL_RESULT"]
    assert start["toolCallId"] == result["toolCallId"] == approved
    assert result["content"] == (NOTICE if unanswered else "submitted")
    assert "private-detail" not in json.dumps(frames)
    assert not resumed.unresolved_tool_calls


async def test_real_graph_only_keeps_the_write_status_in_shared_and_protected_chats() -> None:
    _, records = await _application_tool_events(artifact=True, unanswered=True)
    (failure,) = [r for r in records if r["data"]["event"] == "tool-error"]
    stable = project_stable_event(failure, next_seq=1)
    assert stable.wire_event["data"]["moldy_write_failure"] == "disconnected"
    trace = MessageEvent(
        assistant_msg_id="assistant",
        created_at=datetime.now(UTC),
        events=[stable.persistable_event],
    )
    shared = _public_share_trace(trace).model_dump_json()
    assert "private-detail" not in shared and NOTICE in shared
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce", surface="web_chat")
    (checked,) = await protect_native_fields(stable.wire_event, policy)
    assert checked["data"] == {
        "event": "tool-error",
        "tool_call_id": "original",
        "message": "",
        "moldy_write_failure": "disconnected",
    }
    assert await protect_native_fields(checked, policy) == [checked]
    calls = PublicToolCalls("run", lambda *_: True)
    started = calls.tool(
        {"event": "tool-started", "tool_call_id": "original", "tool_name": "apply"},
        owner=None,
        event_id="started",
    )
    finished = calls.tool(checked["data"], owner=None, event_id="failed")
    public = PublicationChildren(policy)
    frames = [
        safe
        for item in [*started, *finished]
        for safe in await public.project(
            item.model_dump(by_alias=True, mode="json", exclude_none=True)
        )
    ]
    (notice,) = [frame for frame in frames if frame["type"] == "TOOL_CALL_RESULT"]
    assert notice["content"] == NOTICE
    assert notice["metadata"] == {"moldy": {"isError": True, "writeFailure": "disconnected"}}
    assert "private-detail" not in json.dumps(frames)
