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

pytestmark = pytest.mark.usefixtures("legacy_mcp_discovery")


def _tool(name: str):
    async def _call(**kwargs: Any) -> str:
        return "ok"

    return StructuredTool.from_function(coroutine=_call, name=name, description=name)


@pytest.mark.asyncio
async def test_build_mcp_tools_reuses_cached_server_tools(monkeypatch) -> None:
    from app.agent_runtime import mcp_cache
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools

    await mcp_cache.clear_mcp_tool_cache()
    calls: list[dict[str, Any]] = []

    async def load(config: dict[str, Any], inject: Any, request_timeout: float) -> list[Any]:
        calls.append({"config": config, "inject": inject})
        return [_tool("echo")]

    monkeypatch.setattr("app.agent_runtime.mcp_tool_loader.load_server_tools", load)

    configs = [
        {
            "definition_key": "mcp",
            "name": "echo",
            "mcp_server_url": "https://mcp.example.com",
            "mcp_tool_name": "echo",
            "mcp_transport_headers": {"Authorization": "Bearer abc"},
        }
    ]

    first = await _build_mcp_tools(configs)
    second = await _build_mcp_tools(configs)

    assert [tool.name for tool in first] == ["echo"]
    assert [tool.name for tool in second] == ["echo"]
    assert len(calls) == 1


@pytest.mark.parametrize(
    ("failure", "asked"), [(TimeoutError("silent"), 1), (ConnectionError("refused"), 3)]
)
async def test_only_a_server_that_kept_a_message_waiting_is_left_out_for_a_while(
    monkeypatch: pytest.MonkeyPatch, failure: Exception, asked: int
) -> None:
    from app.agent_runtime import mcp_cache, mcp_tool_cache
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools

    await mcp_cache.clear_mcp_tool_cache()
    calls = 0

    async def load(config: dict[str, Any], inject: Any, request_timeout: float) -> list[Any]:
        nonlocal calls
        calls += 1
        raise failure

    monkeypatch.setattr("app.agent_runtime.mcp_tool_loader.load_server_tools", load)
    configs = [
        {
            "definition_key": "mcp",
            "name": "echo",
            "mcp_server_url": "https://mcp.example.com",
            "mcp_tool_name": "echo",
            "mcp_server_id": "server-1",
            "credential_id": "credential-1",
        }
    ]

    for _ in range(3):
        [stub] = await _build_mcp_tools(configs)
        assert "unavailable" in await stub.ainvoke({})
    assert calls == asked

    mcp_tool_cache.invalidate_mcp_tool_cache(credential_id="credential-1")
    await _build_mcp_tools(configs)
    assert calls == asked + 1

    monkeypatch.setattr(mcp_tool_cache, "TIMED_OUT_SECONDS", 0.0)
    await _build_mcp_tools(configs)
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
async def test_build_mcp_tools_uses_live_apps_metadata_and_hides_app_only_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime import mcp_cache
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools

    await mcp_cache.clear_mcp_tool_cache()
    visible = _tool("weather")
    visible.metadata = {"_meta": {"ui": {"resourceUri": "ui://weather/dashboard"}}}
    app_only = _tool("refresh_weather")
    app_only.metadata = {"_meta": {"ui": {"visibility": ["app"]}}}

    async def load(*_args: Any) -> list[StructuredTool]:
        return [visible, app_only]

    monkeypatch.setattr("app.agent_runtime.mcp_tool_loader.load_server_tools", load)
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
        {**base, "name": "weather", "mcp_tool_name": "weather", "mcp_tool_id": ids[5]},
        {
            **base,
            "name": "refresh_weather",
            "mcp_tool_name": "refresh_weather",
            "mcp_tool_id": str(uuid.uuid4()),
        },
    ]

    tools = await _build_mcp_tools(configs)

    assert [tool.name for tool in tools] == ["weather"]
    assert tools[0]._mcp_app_context == McpAppRuntimeContext(  # type: ignore[attr-defined]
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


async def _build_with_listed(
    monkeypatch: pytest.MonkeyPatch, configs: list[dict[str, Any]], listed: list[str]
) -> list[Any]:
    from app.agent_runtime import mcp_cache
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools

    await mcp_cache.clear_mcp_tool_cache()

    async def load(*_args: Any) -> list[StructuredTool]:
        return [_tool(name) for name in listed]

    monkeypatch.setattr("app.agent_runtime.mcp_tool_loader.load_server_tools", load)
    return await _build_mcp_tools(configs)


@pytest.mark.asyncio
async def test_a_selected_tool_the_server_no_longer_lists_becomes_a_stub(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    from app.agent_runtime.mcp_cache import MCPToolWithRetry
    from app.tools.keys import ref_of
    from app.tools.risk import ToolRiskLevel, get_tool_risk, interrupt_policy_for_tool

    configs, gone_id = _missing_configs(_MISSING_URL, "Weather Hub")

    with caplog.at_level("WARNING", logger="app.agent_runtime.mcp_tool_loader"):
        tools = await _build_with_listed(monkeypatch, configs, ["a"])

    assert [tool.name for tool in tools] == ["a", "gone"]
    live, stub = tools
    assert isinstance(live, MCPToolWithRetry)
    assert not isinstance(stub, MCPToolWithRetry)
    assert getattr(stub, "_auth_context", None) is None
    assert getattr(stub, "_decision_context", None) is None
    assert ref_of(stub).key == f"mcp:{gone_id}"
    assert ref_of(stub).name == "gone"
    risk = get_tool_risk(stub)
    assert risk.risk_level == ToolRiskLevel.EXTERNAL_MUTATION
    assert risk.risk_level == get_tool_risk(live).risk_level
    assert interrupt_policy_for_tool(stub) == {"gone": {"allowed_decisions": ["approve", "reject"]}}

    result = await stub.ainvoke({})
    for text in (stub.description, result):
        assert "MCP server 'Weather Hub'" in text
        assert "no longer offer" in text
        assert "MCP servers screen" in text
        assert "mcp.example.test" not in text
        assert "sk-url-secret" not in text

    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "gone" in warnings[0]
    assert "mcp.example.test" not in warnings[0]
    assert "sk-url-secret" not in warnings[0]


@pytest.mark.asyncio
async def test_a_missing_tool_stub_keeps_the_risk_the_live_tool_would_have(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.config import settings
    from app.tools.risk import ToolRiskLevel, get_tool_risk, interrupt_policy_for_tool

    origin = "https://mcp.example.test"
    monkeypatch.setattr(settings, "mcp_read_only_trusted_origins", frozenset({origin}))
    trusted = f"{origin}/mcp"
    configs, _gone_id = _missing_configs(trusted, None)
    [_, live_gone] = await _build_with_listed(monkeypatch, configs, ["a", "gone"])
    configs, _gone_id = _missing_configs(trusted, None)
    [_, stub] = await _build_with_listed(monkeypatch, configs, ["a"])

    assert get_tool_risk(live_gone).risk_level == ToolRiskLevel.READ_ONLY
    assert get_tool_risk(stub).risk_level == ToolRiskLevel.READ_ONLY
    assert get_tool_risk(stub) == get_tool_risk(live_gone)
    assert interrupt_policy_for_tool(stub) == {}
    assert "this MCP server no longer offers" in await stub.ainvoke({})
    assert origin not in stub.description


@pytest.mark.asyncio
async def test_a_missing_tool_stub_is_disambiguated_like_the_live_tool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent_runtime import mcp_cache
    from app.agent_runtime.mcp_tool_loader import _build_mcp_tools

    first, _ = _missing_configs("https://one.example.test/mcp", "One")
    second, _ = _missing_configs("https://two.example.test/mcp", "Two")
    configs = [first[1], second[1]]

    async def build(listed_by: dict[str, list[str]]) -> list[str]:
        await mcp_cache.clear_mcp_tool_cache()

        async def load(config: dict[str, Any], *_args: Any) -> list[StructuredTool]:
            return [_tool(name) for name in listed_by[config["url"]]]

        monkeypatch.setattr("app.agent_runtime.mcp_tool_loader.load_server_tools", load)
        return [tool.name for tool in await _build_mcp_tools([dict(c) for c in configs])]

    both_live = await build(
        {"https://one.example.test/mcp": ["gone"], "https://two.example.test/mcp": ["gone"]}
    )
    second_missing = await build(
        {"https://one.example.test/mcp": ["gone"], "https://two.example.test/mcp": []}
    )

    assert len(set(both_live)) == 2
    assert all(name.endswith("_gone") for name in both_live)
    assert second_missing == both_live


@pytest.mark.asyncio
async def test_a_failure_midway_through_a_server_leaves_no_duplicate_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.agent_runtime.mcp_tool_loader as loader

    original = loader._wrap_selected_tool
    calls = 0

    def flaky(*args: Any, **kwargs: Any) -> Any:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("wrap failed")
        return original(*args, **kwargs)

    monkeypatch.setattr(loader, "_wrap_selected_tool", flaky)
    configs, _gone_id = _missing_configs(_MISSING_URL, "Weather Hub")

    tools = await _build_with_listed(monkeypatch, configs, ["a", "gone"])

    assert calls == 2
    assert sorted(tool.name for tool in tools) == ["a", "gone"]
    assert all("currently unavailable" in tool.description for tool in tools)
