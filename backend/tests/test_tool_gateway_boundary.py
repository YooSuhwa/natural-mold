from __future__ import annotations

import ast

import pytest

from tests.app_sources import app_sources_with
from tests.gateway_calls import calls

_EXTERNAL = {
    "DuckDuckGoSearchResults",
    "DuckDuckGoSearchAPIWrapper",
    "scrape_web_page",
    "_find_or_start",
}
_MCP_CALLS = {"call_tool", "call_tool_mcp", "as_langchain_tool", "call_mcp_tool_once"}
_MCP_ALLOWED = {
    ("services/mcp_apps_service.py", "", "call_mcp_tool_once"): "import for call_bound_tool",
    ("services/mcp_apps_service.py", "call_bound_tool", "call_mcp_tool_once"): (
        "given to the gateway to send with"
    ),
}


def _direct_calls(source: str) -> list[int]:
    return [
        call.node.lineno
        for call in calls(source, include_subclasses=True)
        if call.name in _EXTERNAL
        or call.target.endswith(".runner")
        or (
            call.name in {"_run", "_runner"}
            and call.target.startswith(("app.tools.definitions.", "definitions."))
        )
    ]


@pytest.mark.parametrize(
    "body",
    [
        "definition.runner(context)",
        "getattr(definition, 'runner')(context)",
        "request = definition.runner\nrequest(context)",
        "request: Runner = definition.runner\nstart = request\nstart(context)",
        "from app.tools.definitions.web_scraper import scrape_web_page as read\nread(client, url)",
        "from app.tools.definitions.web_scraper import _run as scrape\nscrape(ctx)",
        "from app.tools.definitions.http_request import _runner as send\nsend(ctx)",
        "import app.tools.definitions.http_request as request\nrequest._runner(ctx)",
        "from app.tools.definitions import http_request as request\nrequest._runner(ctx)",
        "client.DuckDuckGoSearchResults()",
        "class Search(DuckDuckGoSearchAPIWrapper): pass\nSearch()",
        "_find_or_start(context, inputs)",
    ],
)
def test_external_dispatch_is_identified(body: str) -> None:
    assert _direct_calls(body)


def test_unrelated_private_runner_is_not_an_external_tool() -> None:
    assert not _direct_calls("import other as task\ntask._runner(ctx)")


def test_registered_http_runner_is_identified() -> None:
    from app.tools.definitions.http_request import definition

    runner = definition.runner
    assert runner is not None
    source = f"from {runner.__module__} import {runner.__name__} as send\nsend(ctx)"
    assert _direct_calls(source)


def test_external_tool_dispatch_goes_through_the_gateway() -> None:
    direct = {
        path: lines
        for path, source in app_sources_with(
            {
                "runner",
                "DuckDuckGo",
                "scrape_web_page",
                "_find_or_start",
                "app.tools.definitions.",
            }
        )
        if not path.startswith("tool_gateway/executors/")
        and path != "tools/definitions/web_scraper.py"
        and (lines := _direct_calls(source))
    }
    assert not direct, f"외부 도구 호출을 app/tool_gateway/executors/로 옮기세요. {direct}"


def _mcp_uses(source: str) -> set[tuple[str, str]]:
    """Every use or import of a direct MCP call, with the top-level function that holds it."""
    return {
        (getattr(part, "name", ""), name)
        for part in ast.parse(source).body
        for node in ast.walk(part)
        for name in (
            getattr(node, "attr", ""),
            getattr(node, "id", ""),
            node.name if isinstance(node, ast.alias) else "",
        )
        if name in _MCP_CALLS
    }


@pytest.mark.parametrize(
    "body",
    [
        "sdk.call_tool(transport, name, {})",
        "send = partial(sdk.call_tool, transport)",
        "client.call_tool_mcp(name, {})",
        "sdk.as_langchain_tool(definition, connect).ainvoke({})",
        "from app.mcp.sdk import call_tool as send",
        "from app.mcp.invocation import call_mcp_tool_once",
    ],
)
def test_a_direct_mcp_call_is_identified(body: str) -> None:
    assert _mcp_uses(body)


def test_mcp_tools_are_called_through_the_gateway() -> None:
    uses = {
        (path, *use)
        for path, source in app_sources_with(_MCP_CALLS)
        if not path.startswith(("tool_gateway/executors/", "mcp/", "mcp_runtime/"))
        for use in _mcp_uses(source)
    }
    assert uses == set(_MCP_ALLOWED), (
        "MCP 도구 호출을 app/tool_gateway/executors/로 옮기세요. "
        "없앤 호출이면 _MCP_ALLOWED에서도 지우세요."
    )


def _provider_calls(source: str) -> list[int]:
    return [call.node.lineno for call in calls(source) if call.name == "invoke_provider"]


def test_provider_dispatch_is_restricted_to_the_provider_executor() -> None:
    sample = "from app.connections.service import invoke_provider as send\nsend(scope)"
    assert _provider_calls(sample)
    offenders = {
        path: lines
        for path, source in app_sources_with({"invoke_provider"})
        if path != "tool_gateway/executors/provider.py" and (lines := _provider_calls(source))
    }
    assert not offenders, (
        f"외부 연결 실행을 tool_gateway/executors/provider.py에 위임하세요. {offenders}"
    )
