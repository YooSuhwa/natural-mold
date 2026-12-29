from __future__ import annotations

import ast
from collections.abc import Collection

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


def _uses(source: str, names: Collection[str]) -> set[tuple[str, str]]:
    """Every use or import of the names, with the top-level function that holds it."""
    return {
        (getattr(part, "name", ""), name)
        for part in ast.parse(source).body
        for node in ast.walk(part)
        for name in (
            getattr(node, "attr", ""),
            getattr(node, "id", ""),
            node.name if isinstance(node, ast.alias) else "",
        )
        if name in names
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
    assert _uses(body, _MCP_CALLS)


def test_mcp_tools_are_called_through_the_gateway() -> None:
    uses = {
        (path, *use)
        for path, source in app_sources_with(_MCP_CALLS)
        if not path.startswith(("tool_gateway/executors/", "mcp/", "mcp_runtime/"))
        for use in _uses(source, _MCP_CALLS)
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


_HTTP_CLIENTS = {"outbound_http_client", "outbound_model_http_clients", "get_tool_http_client"}
_HTTPX_SENDS = {
    f"httpx.{name}"
    for name in (
        "AsyncClient",
        "Client",
        "delete",
        "get",
        "head",
        "options",
        "patch",
        "post",
        "put",
        "request",
        "stream",
    )
}
_HTTP_FILES = {
    "outbound/client.py": "builds the one client that every file below uses",
    "agent_runtime/tool_factory.py": "hands the client of an agent's tools to the tool gateway",
    "tools/runner.py": "hands the client of a tool test to the tool gateway",
    "agent_runtime/room_news_connection.py": "hands the client of a room to the tool gateway",
    "mcp/sdk.py": "connects to MCP servers for the tool gateway and for server setup",
    "mcp/gateway.py": "reads the OAuth metadata of an MCP server through the relay",
    "mcp_runtime/probe.py": "checks the health of the installed MCP runtime",
    "llm_gateway/adapters.py": "sends for the model gateway",
    "llm_gateway/image_description_wire.py": "sends for the model gateway",
    "agent_runtime/model_provider_builders.py": "gives the model gateway's models their client",
    "agent_runtime/model_client_cache.py": "gives the metered moderation its client",
    "services/model_test.py": "hands the client of an embedding test to the model gateway",
    "services/image_model_wire.py": "image generation reserves its own quote",
    "guardrails/model_pack.py": "the guardrail detector has its own cost and deadline",
    "guardrails/model_settings.py": "tests the connection of the guardrail detector",
    "conversation_gate/korean_detector.py": "asks the detector of this installation",
    "text/korean_terms.py": "asks the word analyzer of this installation",
    "agent_runtime/evaluation_sandbox_policy.py": "checks the health of the installed sandbox",
    "observability/langfuse.py": "reads traces from the configured Langfuse",
    "services/model_catalog/loaders.py": "downloads the public price list",
    "skills/intake/github.py": "downloads the public repository of a skill",
    "services/account_mail_delivery.py": "sends account mail",
    "auth/sso/http.py": "signs in with the company's identity provider",
    "credentials/tester.py": "tests the connection of a saved credential",
    "credentials/mcp_oauth_discovery.py": "signs in to an MCP server",
    "credentials/oauth_service.py": "revokes a Google grant",
    "credentials/calendar_read.py": "reads the calendar that its owner connected",
    "credentials/definitions/google_workspace_oauth2.py": "refreshes a Google token",
}


def _opens_http(source: str) -> bool:
    return bool(_uses(source, _HTTP_CLIENTS)) or any(
        call.name in _HTTP_CLIENTS or call.target in _HTTPX_SENDS
        for call in calls(source, include_subclasses=True)
    )


@pytest.mark.parametrize(
    "body",
    [
        "from app.outbound.client import outbound_http_client as open_client",
        "from app.outbound import client\nclient.outbound_model_http_clients(timeout=5)",
        "getattr(client, 'outbound_http_client')()",
        "from app.agent_runtime.tool_factory import get_tool_http_client",
        "from app.agent_runtime import tool_factory\nopened = tool_factory.get_tool_http_client",
        "import httpx\nhttpx.get('https://example.invalid/search', timeout=5)",
        "from httpx import AsyncClient as Http\nHttp()",
        "import httpx as http\nclass Search(http.Client): pass",
    ],
)
def test_an_http_connection_is_identified(body: str) -> None:
    assert _opens_http(body)


def test_naming_a_type_or_an_error_of_httpx_opens_no_connection() -> None:
    assert not _opens_http(
        "import httpx\ndef read(client: httpx.AsyncClient):\n"
        "    try: return client.get(url)\n    except httpx.HTTPError: return httpx.URL(url)"
    )


def test_http_connections_are_opened_by_reviewed_files_only() -> None:
    openers = {
        path for path, source in app_sources_with(_HTTP_CLIENTS | {"httpx"}) if _opens_http(source)
    }
    assert not openers - set(_HTTP_FILES), (
        "모델은 app/llm_gateway/, 외부 도구는 app/tool_gateway/를 거쳐 부르세요. "
        f"외부 HTTP를 직접 여는 파일: {sorted(openers - set(_HTTP_FILES))}"
    )
    assert not set(_HTTP_FILES) - openers, (
        f"HTTP를 더 열지 않는 파일은 _HTTP_FILES에서 지우세요. {sorted(set(_HTTP_FILES) - openers)}"
    )
