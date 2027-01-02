"""A tool result is kept without the key someone else lent for the call.

The conversation keeps results as they were returned and hides keys when it is read, with
the keys linked at that time; a lent key is taken out before the result is kept. The
reader's own key is left to that reader's masking, as before.
"""

from __future__ import annotations

import base64
import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from langchain_core.messages import ToolMessage
from mcp.types import TextContent
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_tool_loader
from app.agent_runtime.tool_factory import create_tool_for_runtime
from app.credentials import tenant_encryption
from app.mcp import sdk
from app.models.mcp_tool import AgentMcpToolLink
from app.models.tool import AgentToolLink
from app.tool_gateway.borrowed_keys import borrowed_values, settings_keys
from app.tools.domain import ToolRunContext
from app.tools.registry import registry
from tests.authz.d04_support import add_server, add_tool
from tests.authz.e01_support import add_agent, seed
from tests.authz.f05_support import CALLER, OWNER, enforce, run_config, secret
from tests.tool_gateway.dispatch_policy import allow_registered_call

KEY = "made-up-lent-key-77c2"
HEADER = "made-up-lent-header-41aa"
TYPED_KEY = "made-up-typed-key-c418"
ME = f"user:{CALLER}"
Runner = Callable[[ToolRunContext], Any]


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


async def _http_answer(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, runner: Runner, *, owner: Any = OWNER
) -> ToolMessage:
    agent = await add_agent(db, owner=CALLER)
    row = await add_tool(db, owner=owner)
    row.parameters = {
        "method": "GET",
        "url": "https://lookup.example.test",
        "headers": {"X-Api-Key": TYPED_KEY},
        "params": {"team": "inventory-team"},
    }
    row.credential_id, row.credential_mode = (await secret(db, owner, KEY)).id, "shared"
    db.add(AgentToolLink(agent_id=agent.id, tool_id=row.id))
    await allow_registered_call(db, row)
    monkeypatch.setattr(registry.require("http_request"), "runner", runner)
    grants = [(who, "can_use", f"tool:{row.id}") for who in (ME, f"agent:{agent.id}")]
    [config] = await run_config(db, agent, enforce(*grants))
    tool = create_tool_for_runtime(config)
    assert tool is not None
    call = {"type": "tool_call", "id": "asked", "name": tool.name, "args": {}}
    answer = await tool.ainvoke(call)
    assert isinstance(answer, ToolMessage)
    return answer


async def _mcp_answer(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, answer: Callable[[], sdk.CallResult]
) -> ToolMessage:
    agent = await add_agent(db, owner=CALLER)
    server, row = await add_server(db, owner=OWNER)
    server.credential_id, server.credential_mode = (await secret(db, OWNER, KEY)).id, "shared"
    server.headers = {"X-Account": HEADER, "Accept": "application/json"}
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=row.id))
    await allow_registered_call(db, row)

    async def call_tool(*_a: object, **_k: object) -> sdk.CallResult:
        return answer()

    monkeypatch.setattr(sdk, "call_tool", call_tool)
    uses = ("can_invoke", f"mcp_tool:{row.id}"), ("can_use", f"mcp_server:{server.id}")
    grants = [(who, *use) for who in (ME, f"agent:{agent.id}") for use in uses]
    [config] = await run_config(db, agent, enforce(*grants))
    [tool] = await mcp_tool_loader._build_mcp_tools([config])  # noqa: SLF001
    shown = await tool.ainvoke({"type": "tool_call", "id": "asked", "name": tool.name, "args": {}})
    assert isinstance(shown, ToolMessage)
    return shown


def _kept(answer: ToolMessage) -> str:
    return json.dumps([answer.content, answer.artifact], ensure_ascii=False, default=str)


async def test_an_http_answer_is_kept_without_the_lent_key(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def echo(ctx: ToolRunContext) -> dict[str, Any]:
        assert ctx.credentials is not None and ctx.credentials["token"] == KEY
        seen = [f"Bearer {KEY}", f"typed {TYPED_KEY}", "inventory-team"]
        return {"http_status": 200, "body": {"rows": seen, "count": 7}}

    answer = await _http_answer(db, monkeypatch, echo)

    assert answer.status == "success"
    assert KEY not in _kept(answer) and TYPED_KEY not in _kept(answer)
    assert "Bearer <redacted>" in _kept(answer) and "inventory-team" in _kept(answer)


async def test_an_http_failure_is_kept_without_the_lent_key(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def refuse(ctx: ToolRunContext) -> dict[str, Any]:
        request = httpx.Request("GET", "https://lookup.example.test")
        response = httpx.Response(403, text=f"key {KEY} is not allowed", request=request)
        raise httpx.HTTPStatusError(f"refused {KEY}", request=request, response=response)

    answer = await _http_answer(db, monkeypatch, refuse)

    assert answer.status == "error"
    assert KEY not in _kept(answer)


async def test_ones_own_key_is_left_to_the_readers_masking(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def echo(ctx: ToolRunContext) -> dict[str, Any]:
        return {"http_status": 200, "body": f"seen {KEY}"}

    assert f"seen {KEY}" in _kept(await _http_answer(db, monkeypatch, echo, owner=CALLER))


@pytest.mark.parametrize("failed", [False, True])
async def test_an_mcp_answer_is_kept_without_the_lent_key_or_header(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, failed: bool
) -> None:
    def echo() -> sdk.CallResult:
        text = f"key {KEY}, header {HEADER}, type application/json"
        return sdk.CallResult(
            [TextContent(type="text", text=text)], {"echo": [KEY, HEADER], "count": 7}, None, failed
        )

    answer = await _mcp_answer(db, monkeypatch, echo)

    assert answer.status == ("error" if failed else "success")
    assert KEY not in _kept(answer) and HEADER not in _kept(answer)
    assert "application/json" in _kept(answer)


async def test_a_login_pair_is_hidden_while_its_plain_fields_stay_readable(
    db: AsyncSession,
) -> None:
    credential = await secret(db, OWNER, KEY, "http_basic")
    await tenant_encryption.seal(credential, {"username": "reports", "password": KEY}, db=db)
    row = await add_tool(db, owner=OWNER)
    row.credential_id, row.credential_mode = credential.id, "shared"
    agent = await add_agent(db, owner=CALLER)
    db.add(AgentToolLink(agent_id=agent.id, tool_id=row.id))
    await db.commit()
    grants = [(who, "can_use", f"tool:{row.id}") for who in (ME, f"agent:{agent.id}")]
    [config] = await run_config(db, agent, enforce(*grants))

    hidden = borrowed_values(config)

    assert {KEY, base64.b64encode(f"reports:{KEY}".encode()).decode()} <= set(hidden)
    assert "reports" not in hidden


@pytest.mark.parametrize(
    "typed",
    [
        {"headers": {"Origin": "https://app.example.test", "X-Api-Key": TYPED_KEY}},
        {"headers": json.dumps({"Origin": "https://app.example.test", "X-Api-Key": TYPED_KEY})},
        {"headers": {"Ocp-Apim-Subscription-Key": TYPED_KEY}},
        {"body": json.dumps({"callback": "https://app.example.test", "token": TYPED_KEY})},
        {"url": f"https://lookup.example.test/v1?api_key={TYPED_KEY}"},
        f"https://lookup.example.test/mcp?token={TYPED_KEY}",
    ],
)
def test_a_key_typed_into_the_settings_is_found_however_it_was_typed(typed: Any) -> None:
    assert TYPED_KEY in settings_keys(typed)


def test_words_that_only_describe_a_key_or_a_format_stay_readable() -> None:
    settings = {
        "secret_name": "production",
        "tokenType": "Bearer",
        "headers": {"Accept": "application/json", "Api-Version": "2022-06-28"},
        "params": {"region": "korea"},
    }
    assert settings_keys(settings) == set()
