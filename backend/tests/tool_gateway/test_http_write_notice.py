"""The HTTP gateway and its rollback path preserve the same public write warnings."""

from __future__ import annotations

import json

import httpx
import pytest

from app.agent_runtime.tool_failures import MAY_HAVE_RUN
from app.chat_recovery import fence
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings
from app.conversation_gate import private_inputs
from app.tool_gateway.executors import http
from app.tool_gateway.langchain import GatewayTool
from tests.test_tool_failures import _http_tool
from tests.tool_gateway.write_notices import NOTICE, stream_failure


@pytest.mark.parametrize("gateway", [True, False], ids=["gateway", "rollback"])
@pytest.mark.parametrize(
    ("method", "failure", "kind"),
    [
        ("POST", httpx.RemoteProtocolError, "disconnected"),
        ("POST", httpx.ReadTimeout, "timeout"),
        ("POST", httpx.ConnectError, None),
        ("POST", httpx.ConnectTimeout, None),
        ("GET", httpx.ReadTimeout, None),
        ("POST", 503, "unconfirmed"),
        ("POST", 408, "unconfirmed"),
        ("POST", 404, None),
        ("GET", 503, None),
    ],
)
async def test_http_response_or_lost_write_survives_the_tool_callback(
    monkeypatch: pytest.MonkeyPatch,
    gateway: bool,
    method: str,
    failure: type[httpx.TransportError] | int,
    kind: str | None,
) -> None:
    if not gateway:
        monkeypatch.setattr(settings, "tool_gateway_executors", "mcp")
    sends: list[str] = []

    def submit(request: httpx.Request) -> httpx.Response:
        sends.append(request.method)
        if isinstance(failure, int):
            return httpx.Response(failure, json={"detail": "private-detail " + NOTICE})
        raise failure("private-detail", request=request)

    tool = _http_tool(monkeypatch, submit, method)
    assert isinstance(tool, GatewayTool) is gateway
    answer = await stream_failure(tool, kind)
    assert sends == [method]
    assert (MAY_HAVE_RUN in answer.content) == bool(kind)
    if isinstance(failure, int):
        assert f"HTTP {failure}" in answer.content and "private-detail" in answer.content
    else:
        assert "private-detail" not in answer.content


@pytest.mark.parametrize("gateway", [True, False], ids=["gateway", "rollback"])
@pytest.mark.parametrize(
    ("method", "error", "kind"),
    [
        ("POST", TimeoutError, "timeout"),
        ("GET", TimeoutError, None),
        ("POST", RuntimeError, "unconfirmed"),
        ("GET", RuntimeError, None),
    ],
)
async def test_interrupted_http_request_only_warns_after_a_write(
    monkeypatch: pytest.MonkeyPatch,
    gateway: bool,
    method: str,
    error: type[Exception],
    kind: str | None,
) -> None:
    if not gateway:
        monkeypatch.setattr(settings, "tool_gateway_executors", "mcp")
    sent: list[str] = []

    def submit(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        raise error("private-detail")

    tool = _http_tool(monkeypatch, submit, method)
    assert isinstance(tool, GatewayTool) is gateway
    answer = await stream_failure(tool, kind)
    assert sent == [method]
    assert "private-detail" not in answer.content
    assert (MAY_HAVE_RUN in answer.content) == bool(kind)


async def test_invalid_post_body_does_not_report_an_unconfirmed_write(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def submit(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"invalid {request.method} reached the service")

    tool = _http_tool(
        monkeypatch,
        submit,
        "POST",
        parameters={
            "method": "POST",
            "url": "https://crm.example.com/orders",
            "json_body": "private-detail",
        },
    )
    answer = await stream_failure(tool, None)
    assert "private-detail" not in answer.content
    assert MAY_HAVE_RUN not in answer.content


@pytest.mark.parametrize("gateway", [True, False], ids=["gateway", "rollback"])
async def test_http_write_stops_when_ownership_is_lost_before_transport(
    monkeypatch: pytest.MonkeyPatch, gateway: bool
) -> None:
    if not gateway:
        monkeypatch.setattr(settings, "tool_gateway_executors", "mcp")

    async def lost() -> None:
        raise fence.RunOwnershipLost("ownership lost")

    def submit(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"unowned {request.method} reached the service")

    monkeypatch.setattr(http, "before_transport", lost)
    tool = _http_tool(monkeypatch, submit, "POST")
    with pytest.raises(fence.RunOwnershipLost, match="ownership lost"):
        await tool.ainvoke({"name": tool.name, "args": {}, "type": "tool_call", "id": "submit"})


@pytest.mark.parametrize("gateway", [True, False], ids=["gateway", "rollback"])
async def test_fenced_http_deadline_blocks_another_write(
    monkeypatch: pytest.MonkeyPatch, gateway: bool
) -> None:
    if not gateway:
        monkeypatch.setattr(settings, "tool_gateway_executors", "mcp")
    sent: list[str] = []

    def submit(request: httpx.Request) -> httpx.Response:
        sent.append(request.method)
        raise TimeoutError("private-detail")

    tool = _http_tool(monkeypatch, submit, "POST")
    monkeypatch.setattr(fence, "current_run_fence", lambda: object())
    with pytest.raises(ToolRecoveryBlocked, match="recovery_effect_unconfirmed"):
        await tool.ainvoke({"name": tool.name, "args": {}, "type": "tool_call", "id": "submit"})
    assert sent == ["POST"]


@pytest.mark.parametrize("gateway", [True, False], ids=["gateway", "rollback"])
@pytest.mark.parametrize(
    ("error", "kind"), [(TimeoutError, "timeout"), (RuntimeError, "unconfirmed")]
)
async def test_reviewed_write_interrupted_after_restoring_private_arguments(
    monkeypatch: pytest.MonkeyPatch,
    gateway: bool,
    error: type[Exception],
    kind: str,
) -> None:
    if not gateway:
        monkeypatch.setattr(settings, "tool_gateway_executors", "mcp")
    visible = {"message": "답장은 [이메일]"}
    delivered: list[str] = []

    async def approved(
        _tool: str, _identity: list[object], payload: dict[str, str]
    ) -> dict[str, str]:
        assert payload == visible
        return {"[이메일]": "private-detail@example.test"}

    def submit(request: httpx.Request) -> httpx.Response:
        delivered.append(json.loads(request.content)["text"])
        raise error(delivered[-1])

    monkeypatch.setattr(private_inputs, "authorize_arguments", approved)
    tool = _http_tool(
        monkeypatch,
        submit,
        "POST",
        definition_key="google_chat_message",
        parameters={"webhook_url": "https://chat.example.test/incoming"},
    )
    answer = await stream_failure(tool, kind, arguments=visible)
    assert delivered == ["답장은 private-detail@example.test"]
    assert "private-detail" not in answer.content
    assert MAY_HAVE_RUN in answer.content
