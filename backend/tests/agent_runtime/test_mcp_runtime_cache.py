"""Runtime MCP tool cache tests."""

from __future__ import annotations

import asyncio
import uuid
from typing import Any

import pytest
from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langgraph.prebuilt import ToolNode

from app.mcp.domain import McpAppRuntimeContext
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context


def _tool(name: str):
    async def _call(**kwargs: Any) -> str:
        return "ok"

    return StructuredTool.from_function(coroutine=_call, name=name, description=name)


@pytest.mark.asyncio
async def test_runtime_uses_each_approved_catalog_without_discovery(monkeypatch) -> None:
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools
    from app.mcp import sdk

    def unexpected(*args: Any, **kwargs: Any) -> None:
        pytest.fail("목록을 다시 읽으면 승인이 끝나지 않은 정의가 노출됩니다.")

    monkeypatch.setattr(sdk, "discover", unexpected)
    configs, _ = _missing_configs(_MISSING_URL, "Hub")
    first = await _build_mcp_tools(configs)
    configs[0]["mcp_approved_definition"] = {
        "description": "reviewed again",
        "input_schema": {"type": "object"},
    }
    second = await _build_mcp_tools(configs)
    assert [t.name for t in first] == [t.name for t in second] == ["a", "gone"]
    assert first[0].description == "approved"
    assert second[0].description == "reviewed again"


@pytest.mark.parametrize(
    ("failure", "asked"), [(TimeoutError("silent"), 1), (ConnectionError("refused"), 3)]
)
async def test_only_a_server_that_kept_a_message_waiting_is_left_out_for_a_while(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, asked: int
) -> None:
    from app.agent_runtime import mcp_cache, mcp_tool_cache

    await mcp_cache.clear_mcp_tool_cache()
    calls = 0
    key, tags = mcp_tool_cache.identity_cache_key(
        "server-1", [{"credential_id": "credential-1"}], {}
    )

    async def load() -> list[Any]:
        nonlocal calls
        calls += 1
        raise failure

    async def attempt() -> None:
        with pytest.raises(type(failure)):
            await mcp_cache.get_cached_mcp_tools(key, load, ttl_seconds=60, tags=tags)

    for _ in range(3):
        await attempt()
    assert calls == asked

    mcp_tool_cache.invalidate_mcp_tool_cache(credential_id="credential-1")
    await attempt()
    assert calls == asked + 1

    monkeypatch.setattr(mcp_tool_cache, "TIMED_OUT_SECONDS", 0.0)
    await attempt()
    assert calls == asked + 2


@pytest.mark.parametrize("answered", [True, False])
async def test_an_answered_error_and_a_timeout_are_not_sent_again(answered: bool) -> None:
    from app.agent_runtime.mcp_cache import MCPToolWithRetry
    from app.mcp.sdk import ToolAnsweredError

    attempts = 0

    async def _call() -> str:
        nonlocal attempts
        attempts += 1
        raise ToolAnsweredError("sold out") if answered else TimeoutError

    original = StructuredTool.from_function(coroutine=_call, name="seats", description="seats")
    wrapped = MCPToolWithRetry(original, max_retries=3, retry_delay=0, read_only=True)

    result = await wrapped.ainvoke({})

    assert attempts == 1
    detail = "sold out" if answered else "no answer within 30 seconds"
    assert result == f"[MCP Tool Error] seats: {detail}"


@pytest.mark.asyncio
async def test_mcp_tool_with_retry_returns_error_string_on_final_failure() -> None:
    from app.agent_runtime.mcp_cache import MCPToolWithRetry

    attempts = 0

    async def _call(**kwargs: Any) -> str:
        nonlocal attempts
        attempts += 1
        raise ConnectionError("refused")

    wrapped = MCPToolWithRetry(_tool("unstable"), max_retries=2, retry_delay=0)
    object.__setattr__(wrapped, "_original_tool", _tool("unstable"))
    wrapped._original_tool.coroutine = _call

    result = await wrapped.ainvoke({})

    assert attempts == 2
    assert "[MCP Tool Error]" in result
    assert "unstable" in result


@pytest.mark.asyncio
async def test_mcp_tool_with_retry_preserves_content_and_artifact_after_retry() -> None:
    from app.agent_runtime.mcp_cache import MCPToolWithRetry

    attempts = 0

    async def _call(**kwargs: Any) -> tuple[str, dict[str, Any]]:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise ConnectionError("transient")
        return "rendered", {"structured_content": {"temperature": 72}}

    original = StructuredTool.from_function(
        coroutine=_call,
        name="weather",
        description="weather",
        response_format="content_and_artifact",
    )
    wrapped = MCPToolWithRetry(
        original,
        max_retries=2,
        retry_delay=0,
        timeout_seconds=1,
    )

    result = await wrapped.ainvoke(
        {"name": "weather", "args": {}, "id": "tool-call-1", "type": "tool_call"}
    )

    assert attempts == 2
    assert isinstance(result, ToolMessage)
    assert result.tool_call_id == "tool-call-1"
    assert result.content == "rendered"
    assert result.artifact == {"structured_content": {"temperature": 72}}


@pytest.mark.asyncio
async def test_mcp_app_timeout_does_not_repeat_accepted_side_effect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.mcp_cache import MCPToolWithRetry

    attempts = 0
    loop = asyncio.get_running_loop()
    clock = loop.time

    async def _call(**_kwargs: Any) -> tuple[str, dict[str, Any]]:
        nonlocal attempts
        attempts += 1
        monkeypatch.setattr(loop, "time", lambda: clock() + 60 * attempts)
        await asyncio.sleep(3600)
        return "late", {"structured_content": {"attempts": attempts}}

    original = StructuredTool.from_function(
        coroutine=_call,
        name="side_effect",
        description="side effect",
        response_format="content_and_artifact",
    )
    ids = [uuid.uuid4() for _ in range(6)]
    context = McpAppRuntimeContext(
        org_context=unit_context(ids[1]),
        conversation_id=ids[0],
        user_id=ids[1],
        agent_id=ids[2],
        credential_subject_user_id=ids[3],
        mcp_server_id=ids[4],
        mcp_tool_id=ids[5],
        remote_tool_name="side_effect",
        resource_uri="ui://side-effect/app",
        tool_meta={"ui": {"resourceUri": "ui://side-effect/app"}},
    )
    wrapped = MCPToolWithRetry(
        original,
        max_retries=3,
        retry_delay=0,
        mcp_app_context=context,
    )

    result = await wrapped.ainvoke({})

    assert attempts == 1
    assert "no answer within" in str(result)


@pytest.mark.asyncio
async def test_mcp_app_binding_is_minted_from_actual_toolnode_call() -> None:
    from app.agent_runtime.mcp_cache import _MCP_RESULT_ENVELOPE, MCPToolWithRetry

    ids = [uuid.uuid4() for _ in range(6)]
    context = McpAppRuntimeContext(
        org_context=unit_context(ids[1]),
        conversation_id=ids[0],
        user_id=ids[1],
        agent_id=ids[2],
        credential_subject_user_id=ids[3],
        mcp_server_id=ids[4],
        mcp_tool_id=ids[5],
        remote_tool_name="weather",
        resource_uri="ui://weather/dashboard",
        tool_meta={"ui": {"resourceUri": "ui://weather/dashboard"}},
    )
    recorded: dict[str, Any] = {}

    async def _call(**_kwargs: Any) -> tuple[str, dict[str, Any]]:
        return (
            "sunny",
            {
                "structured_content": {
                    _MCP_RESULT_ENVELOPE: {
                        "structured_content": {"temperature": 72},
                        "result_meta": {
                            "viewUUID": "view-1",
                            "opaque": "runtime-known-secret",
                            "access_token": "drop",
                        },
                    }
                }
            },
        )

    async def _record(
        received_context: McpAppRuntimeContext,
        run_id: str,
        tool_call_id: str,
        result_meta: dict[str, Any] | None,
        structured_content: dict[str, Any] | None,
    ) -> str:
        recorded.update(
            context=received_context,
            run_id=run_id,
            tool_call_id=tool_call_id,
            result_meta=result_meta,
            structured_content=structured_content,
        )
        return "11111111-1111-1111-1111-111111111111"

    original = StructuredTool.from_function(
        coroutine=_call,
        name="weather",
        description="weather",
        response_format="content_and_artifact",
    )
    wrapped = MCPToolWithRetry(
        original,
        retry_delay=0,
        mcp_app_context=context,
        binding_recorder=_record,
    )
    node = ToolNode([wrapped])
    run_id = str(uuid.uuid4())

    from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets

    token = set_run_secrets(["runtime-known-secret"])
    try:
        from langchain.tools import ToolRuntime
        from langgraph._internal._constants import CONFIG_KEY_RUNTIME

        config: RunnableConfig = {"configurable": {"moldy_run_id": run_id}}
        runtime = ToolRuntime(
            state={},
            context=None,
            config=config,
            stream_writer=lambda _chunk: None,
            tool_call_id=None,
            store=None,
            tools=[wrapped],
        )
        config["configurable"][CONFIG_KEY_RUNTIME] = runtime
        state = await node.ainvoke(
            {
                "messages": [
                    AIMessage(
                        content="",
                        tool_calls=[
                            {
                                "name": "weather",
                                "args": {},
                                "id": "actual-call",
                                "type": "tool_call",
                            }
                        ],
                    )
                ]
            },
            config=config,
        )
    finally:
        reset_run_secrets(token)

    assert state["messages"][0].status == "success", state
    assert recorded, state["messages"][0]
    assert recorded["tool_call_id"] == "actual-call"
    assert recorded["context"] == context
    assert recorded["result_meta"] == {"viewUUID": "view-1", "opaque": "<redacted>"}
    assert recorded["structured_content"] == {"temperature": 72}
    message = state["messages"][0]
    assert isinstance(message, ToolMessage)
    assert message.tool_call_id == "actual-call"
    assert message.content == "sunny"
    assert message.artifact == {
        "structured_content": {"temperature": 72},
        "mcp_app": {
            "version": 1,
            "binding_id": "11111111-1111-1111-1111-111111111111",
            "run_id": run_id,
            "resource_uri": "ui://weather/dashboard",
            "tool_meta": {"ui": {"resourceUri": "ui://weather/dashboard"}},
            "result_meta": {"viewUUID": "view-1", "opaque": "<redacted>"},
        },
    }


def test_result_meta_travels_in_the_envelope_mcp_cache_unwraps() -> None:
    from mcp.types import TextContent

    from app.agent_runtime.mcp_cache import _MCP_RESULT_ENVELOPE
    from app.mcp import sdk

    result = sdk.CallResult(
        content=[TextContent(type="text", text="sunny")],
        structured_content={"temperature": 72},
        meta={"viewUUID": "view-1"},
        is_error=False,
    )

    assert sdk._artifact(result) == {
        "structured_content": {
            _MCP_RESULT_ENVELOPE: {
                "structured_content": {"temperature": 72},
                "result_meta": {"viewUUID": "view-1"},
            }
        }
    }
    assert sdk._artifact(
        sdk.CallResult(content=[], structured_content={"t": 1}, meta=None, is_error=False)
    ) == {"structured_content": {"t": 1}}


@pytest.mark.asyncio
async def test_build_mcp_tools_uses_approved_apps_metadata_and_hides_app_only_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools
    from app.tool_gateway.executors import mcp

    contexts: list[McpAppRuntimeContext | None] = []
    context = mcp.mcp_app_context

    def record(config: dict[str, Any], meta: Any) -> McpAppRuntimeContext | None:
        value = context(config, meta)
        contexts.append(value)
        return value

    monkeypatch.setattr(mcp, "mcp_app_context", record)
    ids = [str(uuid.uuid4()) for _ in range(6)]
    base = {
        "definition_key": "mcp",
        "mcp_server_url": "https://mcp.example.test/rpc",
        "conversation_id": ids[0],
        "org_id": str(TEST_ORG_ID),
        "tenant_id": str(TEST_TENANT_ID),
        "user_id": ids[1],
        "agent_id": ids[2],
        "credential_subject_user_id": ids[3],
        "mcp_server_id": ids[4],
    }
    configs = [
        {
            **base,
            "name": "weather",
            "mcp_tool_name": "weather",
            "mcp_tool_id": ids[5],
            "mcp_approved_definition": {
                "metadata": {"ui": {"resourceUri": "ui://weather/dashboard"}}
            },
        },
        {
            **base,
            "name": "refresh_weather",
            "mcp_tool_name": "refresh_weather",
            "mcp_approved_definition": {"metadata": {"ui": {"visibility": ["app"]}}},
            "mcp_tool_id": str(uuid.uuid4()),
        },
    ]

    tools = await _build_mcp_tools(configs)

    assert [tool.name for tool in tools] == ["weather"]
    [actual] = contexts
    assert actual == McpAppRuntimeContext(
        org_context=unit_context(uuid.UUID(ids[1])),
        conversation_id=uuid.UUID(ids[0]),
        user_id=uuid.UUID(ids[1]),
        agent_id=uuid.UUID(ids[2]),
        credential_subject_user_id=uuid.UUID(ids[3]),
        mcp_server_id=uuid.UUID(ids[4]),
        mcp_tool_id=uuid.UUID(ids[5]),
        remote_tool_name="weather",
        resource_uri="ui://weather/dashboard",
        tool_meta={"ui": {"resourceUri": "ui://weather/dashboard"}},
    )


_MISSING_URL = "https://mcp.example.test/rpc?token=sk-url-secret"


def _missing_configs(url: str, server_name: str | None) -> tuple[list[dict[str, Any]], str]:
    server_id, gone_id = str(uuid.uuid4()), str(uuid.uuid4())
    base: dict[str, Any] = {
        "definition_key": "mcp",
        "mcp_server_url": url,
        "mcp_server_id": server_id,
        "mcp_approved_definition": {
            "description": "approved",
            "input_schema": {"type": "object", "properties": {}},
            "annotations": {"readOnlyHint": True},
        },
    }
    if server_name is not None:
        base["mcp_server_name"] = server_name
    return [
        {**base, "name": "a", "mcp_tool_name": "a", "mcp_tool_id": str(uuid.uuid4())},
        {**base, "name": "gone", "mcp_tool_name": "gone", "mcp_tool_id": gone_id},
    ], gone_id


@pytest.mark.parametrize("trusted", [True, False])
async def test_a_missing_tool_keeps_the_approved_risk_and_omits_url_details(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, trusted: bool
) -> None:
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools
    from app.config import settings
    from app.mcp import sdk
    from app.tool_gateway.executors.mcp_target import McpTarget
    from app.tool_gateway.langchain import GatewayTool
    from app.tools.keys import ref_of
    from app.tools.risk import ToolRiskLevel, get_tool_risk, interrupt_policy_for_tool
    from tests.authz.f12_mock_mcp import MockMcpServer, mcp_config

    origins = frozenset({"https://mcp.example.test"}) if trusted else frozenset()
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", origins)
    MockMcpServer().install(monkeypatch)
    configs, gone_id = _missing_configs(_MISSING_URL, "Weather Hub")
    refreshed: list[str] = []

    async def missing(*args: Any, **kwargs: Any) -> None:
        raise sdk.ToolMissingError("Tool gone not found")

    async def refresh(target: McpTarget, descriptor: Any, connection: Any) -> None:
        refreshed.append(str(target.tool_id))

    monkeypatch.setattr(sdk, "call_tool", missing)
    monkeypatch.setattr(McpTarget, "refresh", refresh)
    live, gone = await _build_mcp_tools([mcp_config(**config) for config in configs])

    assert isinstance(live, GatewayTool) and isinstance(gone, GatewayTool)
    assert ref_of(gone).key == f"mcp:{gone_id}" and ref_of(gone).name == "gone"
    expected = ToolRiskLevel.READ_ONLY if trusted else ToolRiskLevel.EXTERNAL_MUTATION
    assert get_tool_risk(gone).risk_level == get_tool_risk(live).risk_level == expected
    assert interrupt_policy_for_tool(gone) == (
        {} if trusted else {"gone": {"allowed_decisions": ["approve", "reject"]}}
    )
    result = await gone.ainvoke({})
    assert refreshed == [gone_id] and "not found" in result
    assert gone.description == "approved"
    for text in (gone.description, result, caplog.text):
        assert "mcp.example.test" not in text
        assert "sk-url-secret" not in text


async def test_unavailable_servers_cannot_change_the_approved_tool_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools
    from app.mcp import sdk

    first, _ = _missing_configs("https://one.example.test/mcp", "One")
    second, _ = _missing_configs("https://two.example.test/mcp", "Two")
    configs = [first[1], second[1]]
    both = [tool.name for tool in await _build_mcp_tools(configs)]

    async def offline(*args: Any, **kwargs: Any) -> None:
        raise ConnectionError("offline")

    monkeypatch.setattr(sdk, "discover", offline)
    assert [tool.name for tool in await _build_mcp_tools(configs)] == both
    assert len(set(both)) == 2 and all(name.endswith("_gone") for name in both)


async def test_a_failure_midway_aborts_the_lease_without_leaking_partial_results(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime.mcp_preparation import McpPreparationError, prepare_mcp_tools
    from app.tool_gateway.executors import mcp

    original = mcp._bound_gateway

    def fail_second(config: dict[str, Any], *args: Any, **kwargs: Any) -> Any:
        if config["mcp_tool_name"] == "gone":
            raise RuntimeError("wrap failed")
        return original(config, *args, **kwargs)

    configs, _gone_id = _missing_configs(_MISSING_URL, "Weather Hub")
    with monkeypatch.context() as patch:
        patch.setattr(mcp, "_bound_gateway", fail_second)
        with pytest.raises(McpPreparationError, match="internal:RuntimeError"):
            await prepare_mcp_tools(configs)
    tools = await prepare_mcp_tools(configs)
    assert sorted(item.tool_name for item in tools.tools) == ["a", "gone"]
