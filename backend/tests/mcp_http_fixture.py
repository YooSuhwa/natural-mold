"""A real MCP server over HTTP (FastMCP 4) for client tests: Streamable HTTP and SSE.

``serve(server)`` runs it on a free localhost port in a thread; ``RequestLog`` records each
HTTP request's headers so tests can check what the backend sent.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from fastmcp import FastMCP
from fastmcp.tools.base import ToolResult
from mcp.types import TextContent
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send


@dataclass
class RequestLog:
    headers: list[dict[str, str]] = field(default_factory=list)
    truncated: int = 0


class _Recorder:
    def __init__(
        self,
        app: ASGIApp,
        log: RequestLog,
        truncate: bytes | None = None,
        drop: bytes | None = None,
    ) -> None:
        self.truncate = truncate
        self.drop = drop
        self.app = app
        self.log = log

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            self.log.headers.append(
                {k.decode().lower(): v.decode() for k, v in scope.get("headers", [])}
            )
        if not (self.truncate or self.drop) or scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def cut_response(message: Message) -> None:
            if self.drop and self.drop in message.get("body", b""):
                raise ConnectionResetError("dropped by the test")
            if self.truncate and self.truncate in message.get("body", b""):
                self.log.truncated += 1
                message = {**message, "body": b"{", "more_body": True}
            await send(message)

        await self.app(scope, receive, cut_response)


def weather_server() -> FastMCP:
    server = FastMCP("weather", version="1.0")

    @server.tool(meta={"ui": {"resourceUri": "ui://weather/dashboard"}})
    def search_confluence(query: str) -> ToolResult:
        return ToolResult(
            content=[TextContent(type="text", text=f"Confluence page result for {query}")],
            structured_content={"query": query},
            meta={"viewUUID": "view-1"},
        )

    @server.resource(
        "ui://weather/dashboard",
        mime_type="text/html;profile=mcp-app",
        meta={
            "ui": {"csp": {"connectDomains": ["https://api.weather.test"]}, "prefersBorder": True}
        },
    )
    def dashboard() -> str:
        return "<!doctype html><title>Weather</title>"

    return server


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


@contextmanager
def refusing(status: int, challenge: str) -> Iterator[str]:
    """An endpoint that answers every request with ``status`` and a ``WWW-Authenticate``."""

    async def refuse(scope: Scope, receive: Receive, send: Send) -> None:
        response = JSONResponse({}, status_code=status, headers={"WWW-Authenticate": challenge})
        await response(scope, receive, send)

    with _run(refuse) as base:
        yield f"{base}/mcp"


EXPIRED = 'Bearer error="invalid_token"'


@contextmanager
def refusing_sse_calls(server: FastMCP, status: int) -> Iterator[str]:
    """An SSE server that opens its stream and refuses the POST of every ``tools/call``."""
    http = server.http_app(transport="sse", path="/sse")

    async def mcp(scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["method"] != "POST":
            await http(scope, receive, send)
            return
        body = await Request(scope, receive).body()
        if b"tools/call" in body:
            refusal = Response(status_code=status, headers={"WWW-Authenticate": EXPIRED})
            await refusal(scope, receive, send)
            return

        async def replay() -> Message:
            return {"type": "http.request", "body": body, "more_body": False}

        await http(scope, replay, send)

    with _run(mcp) as base:
        yield f"{base}/sse"


@contextmanager
def refusing_the_reconnect(calls: list[str]) -> Iterator[str]:
    """An endpoint that runs each ``tools/call`` (noted in ``calls``) and then drops its
    response stream after a resumable event, refusing the client's reconnect GET with 401."""

    async def mcp(scope: Scope, receive: Receive, send: Send) -> None:
        request = Request(scope, receive)
        if request.method == "GET" and request.headers.get("last-event-id"):
            response: Response = JSONResponse(
                {}, status_code=401, headers={"WWW-Authenticate": EXPIRED}
            )
        elif request.method != "POST":
            response = Response(status_code=405)
        else:
            message = await request.json()
            method = message.get("method")
            if method == "initialize":
                result = {
                    "protocolVersion": message["params"]["protocolVersion"],
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "mail", "version": "1"},
                }
                response = JSONResponse(
                    {"jsonrpc": "2.0", "id": message["id"], "result": result},
                    headers={"mcp-session-id": "session-1"},
                )
            elif method == "tools/call":
                calls.append(message["params"]["name"])
                response = Response(
                    "id: event-1\nretry: 10\ndata: \n\n", media_type="text/event-stream"
                )
            else:
                response = Response(status_code=202)
        await response(scope, receive, send)

    with _run(mcp) as base:
        yield f"{base}/mcp"


@contextmanager
def _run(app: Any) -> Iterator[str]:
    port = _free_port()
    runner = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not runner.started:
        if time.monotonic() > deadline:
            raise RuntimeError("fixture server did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        runner.should_exit = True
        thread.join(timeout=30)


@contextmanager
def serve(
    server: FastMCP,
    transport: str = "streamable-http",
    *,
    truncate: bytes | None = None,
    drop: bytes | None = None,
) -> Iterator[tuple[str, RequestLog]]:
    """Yield the endpoint URL (``/mcp`` or ``/sse``) and the request log.

    A response that holds ``drop`` ends its connection there instead.
    """
    log = RequestLog()
    path = "/sse" if transport == "sse" else "/mcp"
    http = server.http_app(
        transport=transport,  # type: ignore[arg-type]
        path=path,
        json_response=True if truncate else None,
    )
    app = _Recorder(http, log, truncate, drop)
    with _run(app) as base:
        yield f"{base}{path}", log
