from __future__ import annotations

import asyncio
import socket
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.dependencies import CurrentUser
from app.mcp.client import connect_and_list
from app.mcp.invocation import call_mcp_tool_once, read_mcp_resource_once


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


async def _wait_for_port(port: int) -> None:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        with socket.socket() as sock:
            sock.settimeout(0.1)
            if sock.connect_ex(("127.0.0.1", port)) == 0:
                return
        await asyncio.sleep(0.05)
    raise AssertionError("local MCP Apps fixture did not start")


@asynccontextmanager
async def _weather_server() -> AsyncIterator[str]:
    port = _free_port()
    fixture = Path(__file__).parent / "fixtures" / "mcp_apps_server.py"
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        str(fixture),
        "--port",
        str(port),
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        await _wait_for_port(port)
        yield f"http://127.0.0.1:{port}/mcp"
    finally:
        process.terminate()
        try:
            await asyncio.wait_for(process.wait(), timeout=5)
        except TimeoutError:
            process.kill()
            await process.wait()


@pytest.mark.asyncio
async def test_scripted_mcp_apps_server_discovery_resource_and_tool_call() -> None:
    async with _weather_server() as url:
        discovery = await connect_and_list(transport="streamable_http", url=url)
        resource = await read_mcp_resource_once(
            transport="streamable_http",
            url=url,
            headers=None,
            resource_uri="ui://weather/dashboard",
        )
        result = await call_mcp_tool_once(
            transport="streamable_http",
            url=url,
            headers=None,
            tool_name="weather",
            arguments={"city": "Seoul"},
        )

    assert discovery["success"] is True
    assert discovery["tools"][0]["metadata"] == {"ui": {"resourceUri": "ui://weather/dashboard"}}
    assert discovery["tools"][1]["metadata"] == {"ui": {"visibility": ["app"]}}
    assert resource["contents"][0]["uri"] == "ui://weather/dashboard"
    assert resource["contents"][0]["mimeType"] == "text/html;profile=mcp-app"
    assert "Refresh weather" in resource["contents"][0]["text"]
    assert "rpc('tools/call'" in resource["contents"][0]["text"]
    assert resource["contents"][0]["_meta"] == {
        "ui": {
            "csp": {"connectDomains": ["https://api.weather.example"]},
            "prefersBorder": True,
        }
    }
    assert result["structured_content"] == {
        "city": "Seoul",
        "temperature": 23,
        "condition": "sunny",
    }


@pytest.mark.asyncio
async def test_the_browser_fixture_makes_an_app_that_can_run_its_own_tool(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.routers import e2e_mcp_apps_helpers as helpers
    from app.services import mcp_apps_service
    from tests.authz.e01_support import seed
    from tests.authz.g03_support import seed_conversation
    from tests.authz.unit_scope_fixture import unit_context
    from tests.conftest import TEST_USER_ID, TestSession

    await seed(db)
    conversation = await seed_conversation(db)
    user = CurrentUser(id=TEST_USER_ID, email="app@test.local", name="App")
    monkeypatch.setattr(settings, "e2e_user_email", user.email)
    monkeypatch.setattr(helpers, "get_checkpointer", InMemorySaver)
    monkeypatch.setattr("app.mcp.apps_binding_store.async_session", TestSession)
    context = unit_context(TEST_USER_ID)
    async with _weather_server() as url:
        made = await helpers.create_e2e_mcp_apps_fixture(
            conversation.id,
            helpers.E2EMcpAppsFixtureCreate(server_url=url),
            db=db,
            user=user,
            context=context,
            _csrf=None,
            conversation=conversation,
        )
        app = await mcp_apps_service.authorize_binding(
            db,
            conversation_id=conversation.id,
            run_id=made.run_id,
            tool_call_id=made.tool_call_id,
            context=context,
        )
        refreshed = await mcp_apps_service.call_bound_tool(
            db, app, tool_name="refresh_weather", arguments={"city": "Seoul"}
        )

    assert refreshed["structuredContent"] == {"city": "Seoul", "refreshed": True}
