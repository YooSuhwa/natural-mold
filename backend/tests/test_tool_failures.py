"""A failed tool call is an error result, and a write that may have happened says so."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
from langchain_core.callbacks import AsyncCallbackHandler
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import mcp_tool_loader, tool_factory
from app.agent_runtime.mcp_cache import MCPToolWithRetry
from app.agent_runtime.mcp_preparation import prepare_mcp_tools
from app.agent_runtime.mcp_tool_cache import clear_mcp_tool_cache
from app.agent_runtime.stream_error_messages import audit_error_reason
from app.agent_runtime.tool_failures import MAY_HAVE_RUN, http_answer_failed, http_call_failed
from app.authz import tool_blocks
from app.chat_recovery.fence import RunFence, run_fence_scope
from app.chat_recovery.review_dispatch import dispatch_refusals
from app.mcp import decisions, sdk
from app.models.emergency_stop import EmergencyStop
from app.models.tool import Tool
from app.outbound.client import outbound_http_client
from app.tool_gateway.executors.http import _failed
from app.tool_gateway.results import failure_message
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, seed_agent
from tests.tool_gateway.dispatch_policy import allow_registered_call

Answer = Callable[[httpx.Request], httpx.Response]


class Failures(AsyncCallbackHandler):
    """What the chat hears: LangGraph streams ``tool-error`` from this callback."""

    def __init__(self) -> None:
        self.heard: list[str] = []

    async def on_tool_error(self, error: BaseException, **_kwargs: Any) -> None:
        self.heard.append(str(error))


async def _call(tool: BaseTool, **args: Any) -> ToolMessage:
    failures = Failures()
    call = {"name": tool.name, "args": args, "id": "c1", "type": "tool_call"}
    result = await tool.ainvoke(call, config={"callbacks": [failures]})
    assert isinstance(result, ToolMessage)
    assert failures.heard[-1:] == ([result.content] if result.status == "error" else [])
    return result


def _http_tool(patch: pytest.MonkeyPatch, answer: Answer, method: str, **config: Any) -> BaseTool:
    def client(**kwargs: Any) -> httpx.AsyncClient:
        return outbound_http_client(
            **{**kwargs, "ssrf_guard": False}, transport=httpx.MockTransport(answer)
        )

    patch.setattr(tool_factory, "_TOOL_HTTP_CLIENT", None)
    patch.setattr(tool_factory, "outbound_http_client", client)
    tool = tool_factory.create_tool_for_runtime(
        {
            "definition_key": "http_request",
            "name": "crm",
            "parameters": {"method": method, "url": "https://crm.example.com/orders"},
            **config,
        }
    )
    assert tool is not None
    return tool


@pytest.mark.parametrize(
    ("method", "status", "unsure"),
    [("GET", 404, False), ("POST", 422, False), ("GET", 503, False), ("POST", 503, True)],
)
async def test_an_http_error_status_is_a_failure_that_keeps_the_answer(
    monkeypatch: pytest.MonkeyPatch, method: str, status: int, unsure: bool
) -> None:
    tool = _http_tool(monkeypatch, lambda _: httpx.Response(status, json={"why": "품절"}), method)

    result = await _call(tool)

    assert result.status == "error"
    assert f"HTTP {status}" in result.content and "품절" in result.content
    assert (MAY_HAVE_RUN in result.content) == unsure


def _fence() -> RunFence:
    return RunFence(
        uuid.uuid4(), "worker", 1, uuid.uuid4(), unit_context(TEST_USER_ID), uuid.uuid4()
    )


@pytest.mark.parametrize("status", [408, 503])
@pytest.mark.parametrize("raised", [False, True], ids=["result", "exception"])
def test_answered_write_warns_but_settles_its_receipt(status: int, raised: bool) -> None:
    with run_fence_scope(_fence()), dispatch_refusals() as settled:
        if raised:
            request = httpx.Request("POST", "https://crm.example.test")
            response = httpx.Response(status, request=request)
            failure = http_call_failed(
                "crm", httpx.HTTPStatusError("failed", request=request, response=response)
            )
        else:
            failure = http_answer_failed("crm", status, method="POST", body="품절")
        result = _failed(failure)
        assert result.outcome == "tool_error" and result.may_have_run
        message = failure_message(result, "crm", "write")
    assert message.status == "error" and message.tool_call_id == "write"
    assert f"HTTP {status}" in message.content and MAY_HAVE_RUN in message.content
    if not raised:
        assert "품절" in message.content
    assert settled == [message]


async def test_unanswered_write_without_a_receipt_warns_instead_of_retrying(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    received: list[str] = []

    def disconnected(request: httpx.Request) -> httpx.Response:
        received.append(request.method)
        raise httpx.RemoteProtocolError("disconnected", request=request)

    result = await _call(_http_tool(monkeypatch, disconnected, "POST"))
    assert received == ["POST"]
    assert result.status == "error" and MAY_HAVE_RUN in result.content


def test_the_audit_row_of_an_http_error_keeps_its_status() -> None:
    assert audit_error_reason(http_answer_failed("crm", 404, method="GET")) == "http_404"


def _raises(kind: type[httpx.TransportError]) -> Answer:
    def answer(request: httpx.Request) -> httpx.Response:
        raise kind("secret detail", request=request)

    return answer


def _lost_after_redirect(request: httpx.Request) -> httpx.Response:
    if request.method == "POST":
        return httpx.Response(303, headers={"location": "https://crm.example.com/orders/1"})
    raise httpx.ConnectError("secret detail", request=request)


@pytest.mark.parametrize(
    ("method", "answer", "says", "unsure"),
    [
        ("POST", _raises(httpx.ConnectError), "보내지 않았습니다", False),
        ("POST", _raises(httpx.ConnectTimeout), "보내지 않았습니다", False),
        ("POST", _raises(httpx.ReadTimeout), "응답이 오지 않았습니다", True),
        ("POST", _raises(httpx.RemoteProtocolError), "연결이 끊겼습니다", True),
        ("POST", _lost_after_redirect, "연결이 끊겼습니다", True),
        ("GET", _raises(httpx.ReadTimeout), "응답이 오지 않았습니다", False),
    ],
)
async def test_a_lost_http_call_is_a_failure_and_not_the_end_of_the_run(
    monkeypatch: pytest.MonkeyPatch, method: str, answer: Answer, says: str, unsure: bool
) -> None:
    result = await _call(_http_tool(monkeypatch, answer, method))

    assert result.status == "error"
    assert says in result.content and "secret detail" not in result.content
    assert (MAY_HAVE_RUN in result.content) == unsure


@pytest.mark.parametrize(
    "change", ["off", "unregistered", "stopped", "unknown", "unapproved", None]
)
async def test_an_http_tool_is_checked_again_at_its_call(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str | None
) -> None:
    """Tools are assembled when a run starts, so a later change has to be read per call."""
    _, _, agent = await seed_agent(db)
    row = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        definition_key="http_request",
        name="crm",
        parameters={"method": "POST", "url": "https://crm.example.com/orders"},
    )
    db.add(row)
    if change != "unapproved":
        await allow_registered_call(db, row)
    else:
        await db.commit()
    sent: list[str] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        return httpx.Response(200, json={})

    ids = {"tool_id": row.id, "tenant_id": TEST_TENANT_ID, "agent_id": agent.id}
    tool = _http_tool(monkeypatch, answer, "POST", **{k: str(v) for k, v in ids.items()})
    if change == "off":
        row.enabled = False
    elif change == "unregistered":
        row.registration_state = "pending"
    elif change == "stopped":
        db.add(
            EmergencyStop(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                scope_type="agent",
                scope_id=agent.id,
                scope_name="a",
                reason="r",
                stopped_by=TEST_USER_ID,
                stopped_at=datetime.now(UTC),
            )
        )
    elif change == "unknown":

        def broken(*_args: Any, **_kwargs: Any) -> Any:
            raise ConnectionError

        monkeypatch.setattr(tool_blocks, "tenant_session", broken)
    await db.commit()

    result = await _call(tool)

    assert (result.status, sent) == (("success", ["POST"]) if change is None else ("error", []))
    if change == "unapproved":
        assert "승인이 필요합니다" in result.content


CONTEXT = decisions.DecisionContext.from_config(
    {
        "tenant_id": str(TEST_TENANT_ID),
        "mcp_server_id": str(uuid.uuid4()),
        "mcp_tool_id": str(uuid.uuid4()),
        "mcp_tool_name": "send",
        "moldy_connection": "link",
    },
    risk_level="external_mutation",
    gateway=False,
)


def _mcp_tool(error: Exception | None = None, **options: Any) -> MCPToolWithRetry:
    async def send() -> str:
        if error is not None:
            raise error
        return "sent"

    original = StructuredTool.from_function(coroutine=send, name="send", description="send")
    return MCPToolWithRetry(original, retry_delay=0, **options)


@pytest.mark.parametrize("status", [408, 503])
async def test_answered_mcp_write_does_not_become_an_unanswered_write(status: int) -> None:
    request = httpx.Request("POST", "https://mail.example.test/mcp")
    error = sdk.ServerRefusal(
        "failed",
        request=request,
        response=httpx.Response(status, request=request),
        first_request=False,
    )
    with run_fence_scope(_fence()), dispatch_refusals() as settled:
        result = await _call(_mcp_tool(error))
    assert result.status == "error" and f"HTTP {status}" in result.content
    assert MAY_HAVE_RUN in result.content
    assert settled == [result]


@pytest.mark.parametrize("refusal", ["stopped", "blocked", "link"])
async def test_a_refused_mcp_call_is_a_failure(
    monkeypatch: pytest.MonkeyPatch, refusal: str
) -> None:
    async def yes(*_args: Any) -> bool:
        return True

    async def no(*_args: Any) -> bool:
        return False

    async def nothing(*_args: Any, **_kwargs: Any) -> None:
        return None

    async def blocked(*_args: Any) -> str:
        return "tool_blocked"

    recorded: list[tuple[str, str | None, int]] = []

    async def record(
        _context: Any, *, outcome: str, reason_code: str | None, attempts: int, **_kwargs: Any
    ) -> None:
        recorded.append((outcome, reason_code, attempts))

    monkeypatch.setattr(decisions, "record", record)
    monkeypatch.setattr(
        "app.approvals.emergency.server_stopped", yes if refusal == "stopped" else no
    )
    monkeypatch.setattr(tool_blocks, "call_refusal", blocked if refusal == "blocked" else nothing)
    monkeypatch.setattr("app.authz.moldy_links.permits_dispatch", no if refusal == "link" else yes)

    result = await _call(_mcp_tool(decision_context=CONTEXT))

    assert result.status == "error"
    reasons = {"stopped": "emergency_stop", "blocked": "tool_blocked", "link": "link_revoked"}
    assert recorded == [("denied", reasons[refusal], 0)]


@pytest.mark.parametrize(
    ("error", "read_only", "unsure"),
    [
        (sdk.GatewayRefused("not in this run"), False, False),
        (sdk.ToolAnsweredError("sold out"), False, False),
        (TimeoutError(), False, True),
        (ConnectionError("reset"), False, True),
        (TimeoutError(), True, False),
    ],
)
async def test_a_failed_mcp_call_is_a_failure_and_says_when_it_may_have_run(
    error: Exception, read_only: bool, unsure: bool
) -> None:
    result = await _call(_mcp_tool(error, read_only=read_only, max_retries=1))

    assert result.status == "error"
    assert (MAY_HAVE_RUN in result.content) == unsure


async def test_an_mcp_call_that_reached_no_server_did_not_run() -> None:
    definition = sdk.ToolDefinition("send", "send", {"type": "object", "properties": {}})
    original = sdk.as_langchain_tool(
        definition, lambda: sdk.http_transport("streamable_http", "http://127.0.0.1:9/mcp")
    )

    result = await _call(MCPToolWithRetry(original, max_retries=1))

    assert result.status == "error" and MAY_HAVE_RUN not in result.content


def _config(name: str, host: str) -> dict[str, Any]:
    url = f"https://{host}.example.com/mcp"
    return {"name": name, "mcp_tool_name": name, "mcp_server_url": url, "mcp_server_id": host}


def _listed(names: Sequence[str]) -> list[BaseTool]:
    async def run() -> str:
        return "ran"

    return [StructuredTool.from_function(coroutine=run, name=n, description=n) for n in names]


async def _load(path: str, patch: pytest.MonkeyPatch, answer: Any) -> dict[str, BaseTool]:
    """The tools of a run with two servers, by name; ``answer(host)`` lists a server's tools."""
    from app.config import settings

    patch.setattr(
        settings, "tool_gateway_executors", settings.tool_gateway_executors.replace("mcp", "")
    )
    configs = [_config("search", "one"), _config("send", "two")]
    if path == "lease":

        async def discover(_key: str, config: dict[str, Any], _inject: Any) -> list[BaseTool]:
            return await answer(str(httpx.URL(config["url"]).host).split(".")[0])

        prepared = await prepare_mcp_tools(
            configs, per_server_timeout=60, total_timeout=60, discover=discover
        )
        return {item.tool.name: item.tool for item in prepared.tools}

    async def load(config: dict[str, Any], _inject: Any, _timeout: float) -> list[BaseTool]:
        return await answer(str(httpx.URL(config["url"]).host).split(".")[0])

    await clear_mcp_tool_cache()
    patch.setattr(mcp_tool_loader, "load_server_tools", load)
    return {tool.name: tool for tool in await mcp_tool_loader._build_mcp_tools(configs)}


@pytest.mark.parametrize("path", ["chat", "lease"])
async def test_every_server_is_asked_at_the_same_time(
    monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    both = asyncio.Barrier(2)

    async def answer(host: str) -> list[BaseTool]:
        await both.wait()
        return _listed(["search"] if host == "one" else ["send"])

    tools = await _load(path, monkeypatch, answer)

    assert [(await _call(tool)).content for tool in tools.values()] == ["ran", "ran"]


@pytest.mark.parametrize("path", ["chat", "lease"])
@pytest.mark.parametrize("error", [TimeoutError(), ConnectionError("refused")])
async def test_a_silent_server_costs_the_run_only_its_own_tools(
    monkeypatch: pytest.MonkeyPatch, path: str, error: Exception
) -> None:
    async def answer(host: str) -> list[BaseTool]:
        if host == "two":
            raise error
        return _listed(["search"])

    tools = await _load(path, monkeypatch, answer)

    assert (await _call(tools["search"])).content == "ran"
    result = await _call(tools["send"])
    assert result.status == "error"
    assert "temporarily unavailable" in result.content and MAY_HAVE_RUN not in result.content
