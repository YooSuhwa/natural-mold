"""Only ``app/mcp/sdk.py`` imports the MCP SDK (plan 8.3, D12).

The SDK (``mcp``), FastMCP and the beta ``langchain.mcp`` namespace change between
releases; keeping them behind one module keeps an upgrade to one file.
"""

from __future__ import annotations

import ast

import pytest

from tests.app_sources import app_sources_with
from tests.gateway_calls import calls

SDK_MODULES = ("mcp", "fastmcp", "langchain.mcp", "langchain_mcp_adapters")
ALLOWED = {"mcp/sdk.py"}


def _sdk_imports(source: str) -> list[str]:
    found: list[str] = []
    for node in ast.walk(ast.parse(source)):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names = [node.module]
            if node.module == "langchain":
                names.extend(f"langchain.{a.name}" for a in node.names)
        found += [n for n in names if any(n == m or n.startswith(f"{m}.") for m in SDK_MODULES)]
    for call in calls(source):
        if call.target in {"__import__", "importlib.import_module"}:
            found.extend(
                n
                for n in call.literals
                if any(n == m or n.startswith(f"{m}.") for m in SDK_MODULES)
            )
    return found


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("from mcp import types\n", ["mcp"]),
        ("from langchain import mcp as sdk\n", ["langchain.mcp"]),
        ("from importlib import import_module as load\nload('mcp.client')", ["mcp.client"]),
        ("import importlib\nimportlib.import_module('fastmcp')", ["fastmcp"]),
        ("__import__('langchain_mcp_adapters')", ["langchain_mcp_adapters"]),
        ("import fastmcp.client\n", ["fastmcp.client"]),
        ("from langchain.mcp import MCPAdapter\n", ["langchain.mcp"]),
        ("from app.mcp import sdk\nimport mcpx\nfrom langchain.agents import x\n", []),
    ],
)
def test_the_scanner_finds_sdk_imports(source: str, expected: list[str]) -> None:
    assert _sdk_imports(source) == expected


def test_only_the_sdk_module_imports_the_sdk() -> None:
    offenders = {
        module: found
        for module, source in app_sources_with({name.split(".")[-1] for name in SDK_MODULES})
        if module not in ALLOWED and (found := _sdk_imports(source))
    }
    assert offenders == {}


_MCP_ENTRY_POINTS = {
    "call_tool": {
        ("mcp/sdk.py", "call_tool"),
        ("mcp/sdk.py", "call"),
        ("mcp/invocation.py", "call_mcp_tool_once"),
        ("mcp_runtime/probe.py", "_whoami"),
    },
    "call_mcp_tool_once": {("tool_gateway/executors/mcp.py", "invoke")},
    "as_langchain_tool": {("tool_gateway/executors/mcp.py", "_bound_gateway")},
    "read_resource": {
        ("mcp/sdk.py", "read_resource"),
        ("mcp/invocation.py", "read_mcp_resource_once"),
    },
    "read_mcp_resource_once": {("services/mcp_apps_service.py", "read_bound_resource")},
}


def _outside_mcp_dispatch(module: str, source: str) -> list[int]:
    return [
        call.node.lineno
        for call in calls(source)
        if call.name in _MCP_ENTRY_POINTS
        and (module, call.scope) not in _MCP_ENTRY_POINTS[call.name]
    ]


@pytest.mark.parametrize(
    "source",
    [
        "from app.mcp.invocation import call_mcp_tool_once as send\nsend(binding)",
        "from app.mcp import sdk\ninvoke = sdk.call_tool\ninvoke(conn)",
        "from app.mcp import sdk\ngetattr(sdk, 'as_langchain_tool')(tool)",
        "session.call_tool(name, arguments)",
        "session.read_resource(uri)",
    ],
)
def test_mcp_dispatch_is_restricted_to_its_approved_function(source: str) -> None:
    assert _outside_mcp_dispatch("mcp/invocation.py", source)


def test_mcp_execution_uses_the_tool_gateway() -> None:
    offenders = {
        module: lines
        for module, source in app_sources_with(set(_MCP_ENTRY_POINTS))
        if (lines := _outside_mcp_dispatch(module, source))
    }
    assert not offenders, f"MCP 도구 실행은 tool_gateway/executors/mcp.py에 위임하세요. {offenders}"
