"""The one module that speaks the MCP SDK (mcp 2.x through FastMCP 4; plan 8.3, D12).

Everything else in the backend works with the plain values here (``ToolDefinition``,
``ServerInfo``, ``CallResult``) and LangChain tools, so a change in the SDK, or in the beta
``langchain.mcp`` namespace, stays inside this file (``tests/test_mcp_sdk_boundary.py``).

* Transports: Streamable HTTP and SSE go through ``outbound_http_client`` (shared trust
  store, proxies, the credentialed https-only and destination guards) via a small bridge,
  because the SDK uses ``httpx2`` while the backend's guards are built on ``httpx``. A
  credentialed connection follows redirects only on the same host.
* Tools keep the shape ``langchain-mcp-adapters`` gave them (content blocks plus a
  ``structured_content`` artifact, annotations and ``_meta`` in ``metadata``), so risk
  levels and MCP Apps read the same values. Argument auth (``inject``) is merged into the
  call over the model's arguments and never appears in the model's schema. Result
  ``_meta`` travels in the envelope ``mcp_cache`` unwraps for MCP Apps.
* Servers asking for input mid-call (elicitation) are not offered the capability yet, so a
  call that needs it fails instead of waiting.
"""

from __future__ import annotations

import asyncio
import contextlib
import datetime
import json
import weakref
from collections.abc import AsyncIterator, Callable, Iterator, Mapping
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Literal

import httpx
import httpx2
from fastmcp.client import Client
from fastmcp.client.transports import ClientTransport, SSETransport, StdioTransport
from fastmcp.client.transports.base import TransportOptions
from fastmcp.client.transports.http import StreamableHttpTransport
from langchain_core.messages.content import (
    create_file_block,
    create_image_block,
    create_text_block,
)
from langchain_core.tools import BaseTool, StructuredTool, ToolException
from mcp import ClientSession
from mcp import types as mcp_types
from mcp.shared.exceptions import MCPError
from pydantic import AnyUrl

from app.mcp import gateway
from app.mcp.gateway import GatewayScope, GatewayUnavailable
from app.outbound.client import DEFAULT_TIMEOUT, outbound_http_client
from app.outbound.destination import OutboundBlockedError

Transport = Literal["streamable_http", "sse"]
RESULT_ENVELOPE = "__moldy_mcp_result__"
_READ_TIMEOUT = 300.0


@dataclass(frozen=True, slots=True)
class ServerInfo:
    name: str | None = None
    version: str | None = None


@dataclass(frozen=True, slots=True)
class ToolDefinition:
    """One tool as the server described it (what discovery stores and reviews)."""

    name: str
    description: str
    input_schema: dict[str, Any]
    annotations: dict[str, Any] = field(default_factory=dict)
    meta: dict[str, Any] | None = None

    @classmethod
    def from_sdk(cls, tool: mcp_types.Tool) -> ToolDefinition:
        annotations = (
            tool.annotations.model_dump(exclude_none=True, by_alias=True)
            if tool.annotations
            else {}
        )
        return cls(
            name=tool.name,
            description=tool.description or "",
            input_schema=dict(tool.input_schema or {}),
            annotations=annotations,
            meta=dict(tool.meta) if tool.meta is not None else None,
        )

    def langchain_metadata(self) -> dict[str, Any] | None:
        """The ``metadata`` langchain-mcp-adapters attached: annotations plus ``_meta``."""
        metadata: dict[str, Any] = dict(self.annotations)
        if self.meta is not None:
            metadata["_meta"] = self.meta
        return metadata or None


GATEWAY_REFUSED_CODE = -32001
_NOT_RUN_CODES = frozenset({mcp_types.METHOD_NOT_FOUND, mcp_types.INVALID_PARAMS})


class GatewayRefused(Exception):
    """The gateway refused this call for this run: re-sending it changes nothing."""


class RelayRefused(GatewayRefused):
    """The relay will not connect to the server, so the call was not sent."""

    def __init__(self, reason: gateway.Refusal) -> None:
        super().__init__(gateway.REFUSALS[reason])
        self.reason = reason


class RelayUnreached(httpx2.ConnectError):
    """The relay could not reach the server: ``ConnectError``, as on a direct connection."""

    def __init__(self, reason: gateway.Refusal) -> None:
        super().__init__(gateway.REFUSALS[reason])
        self.reason = reason


@dataclass(frozen=True, slots=True)
class CallResult:
    content: list[Any]
    structured_content: dict[str, Any] | None
    meta: dict[str, Any] | None
    is_error: bool


class _Stream(httpx2.AsyncByteStream):
    def __init__(self, response: httpx.Response) -> None:
        self._response = response

    async def __aiter__(self) -> AsyncIterator[bytes]:
        if self._response.is_stream_consumed:
            yield self._response.content
            return
        async for chunk in self._response.aiter_raw():
            yield chunk

    async def aclose(self) -> None:
        await self._response.aclose()


class _Response(httpx2.Response):
    def raise_for_status(self) -> httpx2.Response:
        """The library's message holds the whole address, where servers take keys."""
        if self.is_success:
            return self
        raise httpx2.HTTPStatusError(
            f"MCP server answered HTTP {self.status_code}", request=self.request, response=self
        )


@dataclass(slots=True)
class _Refusal:
    status_code: int
    headers: list[tuple[str, str]]
    url: str
    method: str = "POST"
    first: bool = False


@dataclass(slots=True)
class _Exchange:
    """Track sent requests and HTTP refusals for one session.

    ``sse``: a refused message (POST) counts as a refusal with any status and ends the
    session through ``stop``. The SDK only logs it and would wait for an answer that the
    stream never brings.

    ``relay_refusal``: set when the gateway's relay answered the last request itself.
    """

    sent: int = 0
    refusals: list[_Refusal] = field(default_factory=list)
    sse: bool = False
    relayed: bool = False
    relay_refusal: gateway.Refusal | None = None
    stop: Callable[[], None] | None = None


class ServerRefusal(httpx.HTTPStatusError):
    """An HTTP refusal from the MCP server. ``first_request``: it answered the first request the
    transport sent, so the server had accepted nothing before refusing (3-7)."""

    def __init__(
        self,
        message: str,
        *,
        request: httpx.Request,
        response: httpx.Response,
        first_request: bool,
    ) -> None:
        super().__init__(message, request=request, response=response)
        self.first_request = first_request


def _tool_request(body: bytes) -> bool:
    try:
        request = json.loads(body)
    except (ValueError, RecursionError):
        return False
    return isinstance(request, dict) and request.get("method") == "tools/call"


class HttpxBridge(httpx2.AsyncBaseTransport):
    """Send the SDK's ``httpx2`` requests through a guarded ``httpx`` client.

    The SDK can turn an HTTP refusal into a generic JSON-RPC error. Preserve auth
    challenges and the status for the tool itself, separately from notification traffic.
    """

    def __init__(self, inner: httpx.AsyncClient, exchange: _Exchange | None = None) -> None:
        self._inner = inner
        self._exchange = exchange if exchange is not None else _Exchange()

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        first = self._exchange.sent == 0
        self._exchange.sent += 1
        self._exchange.relay_refusal = None
        body = await request.aread()
        outgoing = self._inner.build_request(
            request.method,
            str(request.url),
            headers=list(request.headers.multi_items()),
            content=body,
        )
        try:
            response = await self._inner.send(outgoing, stream=True)
            if self._exchange.relayed:
                self._exchange.relay_refusal = await gateway.refusal(response)
        except OutboundBlockedError:
            raise
        except httpx.TimeoutException as exc:
            raise httpx2.ReadTimeout(str(exc), request=request) from exc
        except httpx.ConnectError as exc:
            raise httpx2.ConnectError(str(exc), request=request) from exc
        except httpx.TransportError as exc:
            raise httpx2.ReadError(str(exc), request=request) from exc
        post_error = request.method == "POST" and response.is_error
        refused = self._exchange.sse and post_error
        if response.status_code in (401, 403) or refused or (post_error and _tool_request(body)):
            self._exchange.refusals.append(
                _Refusal(
                    response.status_code,
                    list(response.headers.multi_items()),
                    str(request.url),
                    request.method,
                    first,
                )
            )
        if refused and self._exchange.stop is not None:
            self._exchange.stop()
        return _Response(
            response.status_code,
            headers=list(response.headers.multi_items()),
            stream=_Stream(response),
            request=request,
        )

    async def aclose(self) -> None:
        await self._inner.aclose()


def _timeout(value: httpx2.Timeout | None) -> httpx.Timeout:
    if value is None:
        return httpx.Timeout(DEFAULT_TIMEOUT, read=_READ_TIMEOUT)
    return httpx.Timeout(connect=value.connect, read=value.read, write=value.write, pool=value.pool)


async def _same_host_redirects_only(response: httpx2.Response) -> None:
    """A credentialed connection never follows a redirect to another host."""
    if not response.is_redirect:
        return
    location = response.headers.get("location")
    if location is None:
        return
    target = response.request.url.join(location)
    origin = response.request.url
    if (target.host, target.port) != (origin.host, origin.port):
        raise OutboundBlockedError(f"redirect to another host '{target.host}' blocked")


def http_client_factory(
    *, credentialed: bool, exchange: _Exchange | None = None
) -> Callable[..., httpx2.AsyncClient]:
    """The SDK's ``httpx_client_factory`` over ``outbound_http_client``.

    A credentialed connection is https only (``CREDENTIAL_HTTP_ALLOWED_HOSTS`` excepted)
    and follows redirects only on the same host.
    """

    def factory(
        headers: dict[str, str] | None = None,
        timeout: httpx2.Timeout | None = None,
        auth: httpx2.Auth | None = None,
        follow_redirects: bool = False,
    ) -> httpx2.AsyncClient:
        inner = outbound_http_client(timeout=_timeout(timeout), https_only=credentialed)
        hooks = {"response": [_same_host_redirects_only]} if credentialed else {}
        return httpx2.AsyncClient(
            headers=headers,
            timeout=timeout or httpx2.Timeout(DEFAULT_TIMEOUT, read=_READ_TIMEOUT),
            auth=auth,
            follow_redirects=follow_redirects,
            event_hooks=hooks,
            transport=HttpxBridge(inner, exchange),
        )

    return factory


class _RelayAuth(httpx2.Auth):
    """A fresh relay token on every request, so a long run never carries an expired one."""

    def __init__(self, relay: gateway.Relay) -> None:
        self._relay = relay

    def auth_flow(self, request: httpx2.Request) -> Iterator[httpx2.Request]:
        request.headers["Authorization"] = f"Bearer {self._relay.token()}"
        yield request


def http_transport(
    transport: str,
    url: str,
    headers: Mapping[str, str] | None = None,
    *,
    credentialed: bool = False,
    scope: GatewayScope | None = None,
) -> ClientTransport:
    """A transport to an external MCP server.

    With ``MCP_GATEWAY_ENABLED`` it goes to the runtime's relay instead (decision D10): the
    upstream URL and ``headers`` are sealed into per-request relay tokens with ``scope``, and
    nothing connects to the server from here.
    """
    if gateway.enabled():
        relay = gateway.relay(
            transport, url, headers, credentialed=credentialed, scope=scope or GatewayScope()
        )
        return _http_transport(
            transport, relay.url, None, credentialed=False, auth=_RelayAuth(relay)
        )
    return _http_transport(transport, url, headers, credentialed=credentialed)


def runtime_transport(url: str, headers: Mapping[str, str]) -> ClientTransport:
    """A transport to one of the runtime's own servers (never relayed)."""
    return _http_transport("streamable_http", url, headers, credentialed=False)


def _http_transport(
    transport: str,
    url: str,
    headers: Mapping[str, str] | None,
    *,
    credentialed: bool,
    auth: httpx2.Auth | None = None,
) -> ClientTransport:
    exchange = _Exchange(sse=transport == "sse", relayed=isinstance(auth, _RelayAuth))
    factory = http_client_factory(credentialed=credentialed, exchange=exchange)
    built: ClientTransport
    if transport == "sse":
        built = SSETransport(
            url, headers=dict(headers or {}), auth=auth, httpx_client_factory=factory
        )
    elif transport == "streamable_http":
        built = StreamableHttpTransport(
            url, headers=dict(headers or {}), auth=auth, httpx_client_factory=factory
        )
    else:
        raise ValueError(f"transport '{transport}' is not an HTTP transport")
    _EXCHANGES[built] = exchange
    return built


_EXCHANGES: weakref.WeakKeyDictionary[ClientTransport, _Exchange] = weakref.WeakKeyDictionary()


def _status_error(refusal: _Refusal) -> ServerRefusal:
    request = httpx.Request(refusal.method, refusal.url)
    response = httpx.Response(refusal.status_code, headers=refusal.headers, request=request)
    return ServerRefusal(
        f"MCP server answered HTTP {refusal.status_code}",
        request=request,
        response=response,
        first_request=refusal.first,
    )


def _relay_error(reason: gateway.Refusal) -> RelayRefused | RelayUnreached:
    return RelayUnreached(reason) if reason in gateway.UNREACHED else RelayRefused(reason)


def stdio_transport(command: str, args: list[str], env: dict[str, str] | None) -> ClientTransport:
    if gateway.enabled():
        raise GatewayUnavailable("The MCP gateway cannot launch a local stdio process.")
    return StdioTransport(command=command, args=args, env=env or None)


class _Session(ClientSession):
    async def validate_tool_result(self, name: str, result: mcp_types.CallToolResult) -> None:
        """The SDK runs the server's own regexes over the result, which can stop the process."""


def _client(transport: ClientTransport, request_timeout: float | None) -> Client[Any]:
    client = Client(transport, timeout=request_timeout, init_timeout=request_timeout)
    client._transport_options = TransportOptions(session_class=_Session)  # noqa: SLF001
    return client


def _set_end(limit: asyncio.Timeout, when: float | None) -> None:
    """End the session's body at ``when``, unless it has ended already."""
    with contextlib.suppress(RuntimeError):
        limit.reschedule(when)


@asynccontextmanager
async def session(
    transport: ClientTransport, *, request_timeout: float | None = None
) -> AsyncIterator[Client[Any]]:
    """An initialized client for one exchange.

    An HTTP refusal for a tool call, an SSE message or authentication is raised as
    ``ServerRefusal`` with its status and any ``WWW-Authenticate`` challenge. A connection
    that the gateway's relay did not make is raised as ``RelayRefused`` or ``RelayUnreached``.
    Its later refusals are not: a call that it passed on and then lost may have run.
    """
    exchange = _EXCHANGES.get(transport)
    connected = False
    try:
        async with asyncio.timeout(None) as limit:
            if exchange is not None:
                exchange.sent = 0
                exchange.refusals.clear()
                exchange.relay_refusal = None
                exchange.stop = lambda: _set_end(limit, 0)
            async with _client(transport, request_timeout) as client:
                connected = True
                yield client
                if exchange is not None:
                    exchange.stop = None
                _set_end(limit, None)
    except Exception as exc:
        if exchange is not None and exchange.relay_refusal is not None and not connected:
            raise _relay_error(exchange.relay_refusal) from exc
        if exchange is not None and exchange.refusals:
            raise _status_error(exchange.refusals[0]) from exc
        if isinstance(exc, httpx2.HTTPStatusError):
            raise _status_error(
                _Refusal(
                    exc.response.status_code,
                    list(exc.response.headers.multi_items()),
                    str(exc.request.url),
                    exc.request.method,
                )
            ) from exc
        raise


async def discover(
    transport: ClientTransport, *, request_timeout: float | None = None
) -> tuple[ServerInfo, list[ToolDefinition]]:
    """The server's name and tools. ``TimeoutError`` when it does not answer in time."""
    async with asyncio.timeout(request_timeout), session(transport) as client:
        tools = await client.list_tools()
        info = client.server_info
        server = ServerInfo(info.name, info.version) if info is not None else ServerInfo()
        return server, [ToolDefinition.from_sdk(tool) for tool in tools]


@dataclass(slots=True)
class CallProgress:
    """How far a tool call got before it failed."""

    connecting: bool = False
    sent: bool = False

    @property
    def never_sent(self) -> bool:
        return self.connecting and not self.sent


_PROGRESS: ContextVar[CallProgress | None] = ContextVar("moldy_mcp_call_progress", default=None)


@contextmanager
def call_progress() -> Iterator[CallProgress]:
    """Follow the ``call_tool`` made inside; one made by other means leaves it as it is."""
    token = _PROGRESS.set(progress := CallProgress())
    try:
        yield progress
    finally:
        _PROGRESS.reset(token)


async def call_tool(
    transport: ClientTransport,
    name: str,
    arguments: dict[str, Any],
    *,
    request_timeout: float | None = None,
) -> CallResult:
    """One tool call. ``TimeoutError`` when it takes longer than ``request_timeout``.

    The SDK reports its own request timeout with the code of a gateway refusal, which would
    say that a call that may have run never did. So this function keeps the time itself.
    """
    progress = _PROGRESS.get() or CallProgress()
    progress.connecting = True
    async with asyncio.timeout(request_timeout), session(transport) as client:
        progress.sent = True
        try:
            result = await client.call_tool_mcp(name, arguments)
        except MCPError as exc:
            if exc.error.code == GATEWAY_REFUSED_CODE and gateway.enabled():
                raise GatewayRefused(exc.error.message) from None
            if exc.error.code in _NOT_RUN_CODES:
                raise answered_error(name, exc.error.message) from None
            raise
    return CallResult(
        content=list(result.content),
        structured_content=result.structured_content,
        meta=result.meta,
        is_error=result.is_error,
    )


async def read_resource(
    transport: ClientTransport, uri: str, *, request_timeout: float | None = None
) -> list[Any]:
    async with session(transport, request_timeout=request_timeout) as client:
        return list(await client.read_resource(AnyUrl(uri)))


def connection_closed(error: BaseException) -> bool:
    """The SDK's own report that the connection ended before an answer, as SSE does.

    Servers use its code for errors of their own, so the message has to match as well.
    """
    return isinstance(error, MCPError) and (error.error.code, error.error.message) == (
        mcp_types.CONNECTION_CLOSED,
        "Connection closed",
    )


class ToolAnsweredError(ToolException):
    """The server ran the call and answered with an error, so its outcome is known."""


class ToolMissingError(ToolAnsweredError):
    """The selected tool is missing from the server's current catalog."""


def answered_error(name: str, message: str) -> ToolAnsweredError:
    text = message.casefold().strip()
    if name.casefold() in text and (
        text.startswith(("unknown tool", "no such tool", "tool not found"))
        or (text.startswith("tool ") and text.endswith((" not found", " does not exist")))
    ):
        return ToolMissingError(message)
    return ToolAnsweredError(message)


def _content_block(content: Any) -> Any:
    if isinstance(content, mcp_types.TextContent):
        return create_text_block(text=content.text)
    if isinstance(content, mcp_types.ImageContent):
        return create_image_block(base64=content.data, mime_type=content.mime_type)
    if isinstance(content, mcp_types.ResourceLink):
        mime = content.mime_type or None
        if mime and mime.startswith("image/"):
            return create_image_block(url=str(content.uri), mime_type=mime)
        return create_file_block(url=str(content.uri), mime_type=mime)
    if isinstance(content, mcp_types.EmbeddedResource):
        resource = content.resource
        if isinstance(resource, mcp_types.TextResourceContents):
            return create_text_block(text=resource.text)
        mime = resource.mime_type or None
        if mime and mime.startswith("image/"):
            return create_image_block(base64=resource.blob, mime_type=mime)
        return create_file_block(base64=resource.blob, mime_type=mime)
    if isinstance(content, mcp_types.AudioContent):
        size = len(content.data) * 3 // 4
        return create_text_block(text=f"[audio: {content.mime_type}, {size} bytes]")
    raise ValueError(f"Unsupported MCP content type: {type(content).__name__}")


def _artifact(result: CallResult) -> dict[str, Any] | None:
    if result.meta is not None:
        return {
            "structured_content": {
                RESULT_ENVELOPE: {
                    "structured_content": result.structured_content,
                    "result_meta": result.meta,
                }
            }
        }
    if result.structured_content is not None:
        return {"structured_content": result.structured_content}
    return None


_NAMED = {
    "$defs",
    "definitions",
    "dependencies",
    "dependentRequired",
    "dependentSchemas",
    "patternProperties",
    "properties",
}
"""The keys below these are names that the server chose, so ``properties`` there is one too."""
_PLAIN_VALUES = {"const", "default", "enum", "examples"}


def model_schema(stored: Mapping[str, Any]) -> dict[str, Any]:
    """The input schema as the model gets it.

    Some servers write ``null`` for an empty list, also inside an argument. Tool search stops
    at that, and so does a model provider. The stored definition keeps the server's own words.
    """
    schema: dict[str, Any] = json.loads(json.dumps(dict(stored)))
    nodes: list[Any] = [schema]
    while nodes:
        node = nodes.pop()
        if isinstance(node, list):
            nodes.extend(node)
        if not isinstance(node, dict):
            continue
        if "properties" in node and not isinstance(node["properties"], dict):
            node["properties"] = {}
        if "required" in node:
            names = node["required"]
            listed = names if isinstance(names, list) else []
            node["required"] = [name for name in listed if isinstance(name, str)]
        for key, value in node.items():
            if key in _NAMED and isinstance(value, dict):
                nodes.extend(value.values())
            elif key not in _PLAIN_VALUES:
                nodes.append(value)
    return schema


def as_langchain_tool(
    definition: ToolDefinition,
    make_transport: Callable[[], ClientTransport],
    *,
    inject: Mapping[str, Any] | None = None,
    request_timeout: float | None = None,
) -> BaseTool:
    """A LangChain tool that opens one session per call (``make_transport`` each time).

    ``inject`` (argument auth) is removed from the schema the model sees and overrides any
    value the model sends for the same field.
    """
    hidden = set(inject or {})
    schema = model_schema(definition.input_schema)
    if hidden:
        properties = dict(schema.get("properties", {}))
        for key in hidden:
            properties.pop(key, None)
        schema["properties"] = properties
        schema["required"] = [r for r in schema.get("required", []) if r not in hidden]

    async def call(**arguments: Any) -> tuple[list[Any], dict[str, Any] | None]:
        from app.conversation_gate.private_inputs import current_contact, restore, scrub

        merged = {**arguments, **dict(inject or {})}
        private = current_contact(definition.name)
        if private is not None:
            from app.conversation_gate.web_content import checked_json

            policy, query = private
            if isinstance(query, str) and "query" in hidden:
                raise ToolException("Private search unavailable")
            try:
                result = await call_tool(
                    make_transport(),
                    definition.name,
                    {**restore(arguments, query), **dict(inject or {})}
                    if isinstance(query, dict)
                    else {**merged, "query": query},
                    request_timeout=request_timeout,
                )
                if result.is_error:
                    raise ToolAnsweredError
                texts = [
                    item.text if isinstance(query, dict) else item.text.replace(query, "[개인정보]")
                    for item in result.content
                    if isinstance(item, mcp_types.TextContent)
                ]
                clean = (
                    await scrub(texts, query)
                    if isinstance(query, dict)
                    else await checked_json(policy, texts, direction="egress")
                )
                return [create_text_block(text=text) for text in clean], None
            except Exception as exc:
                from app.agent_runtime.mcp_auth_errors import classify_mcp_error

                auth_error = classify_mcp_error(exc)
                if auth_error:
                    raise auth_error from None
                if isinstance(exc, GatewayRefused):
                    raise GatewayRefused("Contact search denied") from None
                if isinstance(exc, ToolAnsweredError):
                    raise ToolAnsweredError("Contact search failed") from None
                raise ToolException("Contact search failed") from None
        result = await call_tool(
            make_transport(), definition.name, merged, request_timeout=request_timeout
        )
        blocks = [_content_block(item) for item in result.content]
        if not blocks and result.structured_content is not None:
            text = json.dumps(result.structured_content, ensure_ascii=False)
            blocks = [create_text_block(text=text)]
        if result.is_error:
            texts = [b.get("text", "") for b in blocks if b.get("type") == "text"]
            raise answered_error(definition.name, "\n".join(texts) if texts else str(blocks))
        return blocks, _artifact(result)

    return StructuredTool(
        name=definition.name,
        description=definition.description,
        args_schema=schema,
        coroutine=call,
        response_format="content_and_artifact",
        metadata=definition.langchain_metadata(),
    )


def jsonable(value: Any) -> Any:
    """SDK values as plain JSON (camelCase field names, as on the wire)."""
    if value is None or isinstance(value, (str, int, float, bool)):
        return value
    if isinstance(value, AnyUrl):
        return str(value)
    if isinstance(value, (list, tuple)):
        return [jsonable(v) for v in value]
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, datetime.datetime):
        return value.isoformat()
    model_dump = getattr(value, "model_dump", None)
    if callable(model_dump):
        return jsonable(model_dump(by_alias=True, exclude_none=True, mode="json"))
    if hasattr(value, "__dict__"):
        return jsonable(vars(value))
    return str(value)


__all__ = [
    "RESULT_ENVELOPE",
    "CallResult",
    "GatewayRefused",
    "GatewayScope",
    "GatewayUnavailable",
    "HttpxBridge",
    "RelayRefused",
    "RelayUnreached",
    "ServerInfo",
    "ServerRefusal",
    "answered_error",
    "ToolDefinition",
    "as_langchain_tool",
    "call_tool",
    "discover",
    "http_client_factory",
    "http_transport",
    "jsonable",
    "model_schema",
    "read_resource",
    "runtime_transport",
    "session",
    "stdio_transport",
]
