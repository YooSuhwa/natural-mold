"""The MCP gateway relay: the backend's only way to an external MCP server (plan 8.2, D10).

The backend sends every Streamable HTTP and SSE request for an external MCP server to
``/relay/<path>`` with a relay token (``server="relay"``). The token seals the upstream
server's URL and headers, credentials included (``tokens.open_upstream``), plus what this
connection may do:

* ``tools``: the tool names ``tools/call`` may name (``null``: none may be called, e.g. a
  discovery). A call outside the list is answered here with a JSON-RPC error and never
  reaches the server.
* ``resources``: whether ``resources/read`` is allowed (MCP Apps).
* ``https_only``: a credentialed connection never goes out over plain http.
* ``private``: the operator lets this host be at a private address
  (``OUTBOUND_PRIVATE_ALLOWED_HOSTS`` of the backend). Any other host has to be public.

The request goes to the upstream origin at the same path (an SSE server's message endpoint
included: its ``endpoint`` event is rewritten to point back here). Redirects are refused,
so a server cannot move a credentialed request elsewhere. Upstream 401/403 answers and
their challenges pass through unchanged for the backend's auth handling; the relay's own
refusals use other statuses so they are never taken for the upstream's. Nothing is
retried and nothing is stored: replicas share nothing.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import socket
from collections.abc import AsyncIterator, Iterable
from itertools import chain, zip_longest
from typing import Any, Final
from urllib.parse import urlsplit

import anyio
import httpx2
from starlette.background import BackgroundTask
from starlette.requests import Request
from starlette.responses import JSONResponse, Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from moldy_mcp_runtime import tokens

logger = logging.getLogger(__name__)

RELAY: Final = "relay"
MAX_BODY_BYTES: Final = 8 * 1024 * 1024
TOOL_NOT_ALLOWED: Final = -32001
_HOP_BY_HOP: Final = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
        "host",
        "content-length",
    }
)
_TIMEOUT: Final = httpx2.Timeout(30.0, read=300.0)
_NEXT_ADDRESS_SECONDS: Final = 5
_MOST_ADDRESSES: Final = 4
_METADATA: Final = tuple(
    map(
        ipaddress.ip_network,
        ("fd00:ec2::/32", "fd20:ce::254", "100.100.100.200", "168.63.129.16", "192.0.0.192"),
    )
)
_ENDS_IN_IPV4: Final = tuple(
    map(ipaddress.ip_network, ("64:ff9b::/96", "64:ff9b:1::/48", "::ffff:0:0:0/96", "::/96"))
)


class Refused(Exception):
    def __init__(self, status: int, error: str) -> None:
        super().__init__(error)
        self.status = status
        self.error = error


def _refusal(status: int, error: str) -> Response:
    return JSONResponse({"error": error}, status_code=status, headers={"X-Moldy-Relay": "refused"})


def _jsonrpc_error(request_id: Any, message: str) -> Response:
    body = {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": TOOL_NOT_ALLOWED, "message": message},
    }
    return JSONResponse(body, status_code=200, headers={"X-Moldy-Relay": "refused"})


def _claims(request: Request) -> tuple[tokens.RunClaims, dict[str, Any]]:
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    try:
        if scheme.lower() != "bearer" or not value:
            raise tokens.TokenError("missing token")
        claims = tokens.verify(value, server=RELAY)
        if claims.upstream is None:
            raise tokens.TokenError("no upstream")
        upstream = tokens.open_upstream(claims.upstream, claims.token_id)
    except tokens.TokenError as exc:
        raise Refused(407, "relay token refused") from exc
    return claims, upstream


def _metadata(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    return any(address in network for network in _METADATA)


def _public(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(address, ipaddress.IPv6Address):
        if address.is_site_local or address.teredo is not None:
            return False
        embedded = address.ipv4_mapped or address.sixtofour
        if embedded is not None and not _public(embedded):
            return False
    if _metadata(address):
        return False
    return address.is_global and not address.is_multicast and not address.is_reserved


def _leads_to(address: ipaddress.IPv6Address) -> list[ipaddress.IPv4Address]:
    found = [address.ipv4_mapped, address.sixtofour, *(address.teredo or ())]
    if any(address in network for network in _ENDS_IN_IPV4):
        found.append(ipaddress.IPv4Address(int(address) & 0xFFFFFFFF))
    return [inner for inner in found if inner is not None]


def _internal(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Cloud metadata answers on link-local addresses, and on one of its own at AWS, Google,
    Alibaba, Azure and Oracle. No exemption opens any of them, nor an IPv6 address that leads
    to one."""
    if isinstance(address, ipaddress.IPv6Address) and not all(map(_internal, _leads_to(address))):
        return False
    closed = address.is_link_local or address.is_unspecified or address.is_multicast
    return not closed and not _metadata(address)


async def checked_addresses(host: str, *, private: bool = False) -> list[str]:
    """The addresses to try, when every address of the upstream may be dialed.

    There are only a few to try: whoever owns the name decides how many it has, and each one
    that does not answer makes the caller wait. IPv6 and IPv4 take turns, for a network that
    reaches only one of them."""
    allowed = _internal if private else _public
    try:
        infos = await anyio.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise Refused(502, "upstream host does not resolve") from exc
    if not infos:
        raise Refused(502, "upstream host does not resolve")
    for info in infos:
        address = ipaddress.ip_address(info[4][0])
        if not allowed(address):
            raise Refused(502, "upstream address blocked")
    found = list(dict.fromkeys(str(info[4][0]) for info in infos))
    first = [address for address in found if (":" in address) == (":" in found[0])]
    other = [address for address in found if address not in first]
    turns = chain.from_iterable(zip_longest(first, other))
    return [address for address in turns if address][:_MOST_ADDRESSES]


async def dial(
    client: httpx2.AsyncClient, request: httpx2.Request, addresses: list[str]
) -> httpx2.Response:
    """Send the request to the first checked address that takes a connection.

    It keeps the original Host and TLS name. A connection that was never made carried nothing,
    so trying the next address does not send the request twice.
    """
    url, limits = request.url, request.extensions["timeout"]
    request.headers["Host"] = url.netloc.decode("ascii")
    request.extensions["sni_hostname"] = url.raw_host.decode("ascii")
    for address in addresses[:-1]:
        request.url = url.copy_with(host=address)
        request.extensions["timeout"] = {**limits, "connect": _NEXT_ADDRESS_SECONDS}
        try:
            return await client.send(request, stream=True)
        except (httpx2.ConnectError, httpx2.ConnectTimeout):
            continue
    request.url = url.copy_with(host=addresses[-1])
    request.extensions["timeout"] = limits
    return await client.send(request, stream=True)


def _forward_headers(request: Request, upstream_headers: dict[str, Any]) -> dict[str, str]:
    out = {
        key: value
        for key, value in request.headers.items()
        if key.lower() not in _HOP_BY_HOP
        and key.lower() != "authorization"
        and not key.lower().startswith("x-moldy-")
    }
    out.update({str(k): str(v) for k, v in upstream_headers.items()})
    return out


BLOCKED_PREFIX: Final = "moldy-gateway-blocked:"


def _check_call(
    body: bytes, request: Request, upstream: dict[str, Any]
) -> tuple[Response | None, bytes]:
    """Refuse a call this connection may not make; returns ``(answer, body to relay)``.

    Streamable HTTP gets the JSON-RPC error here. An SSE connection answers on its event
    stream, which the relay does not hold, so the request is relayed renamed instead: the
    server cannot run a tool or read a resource by a name that does not exist, and says so on
    the stream.
    """
    try:
        message = json.loads(body)
    except ValueError as exc:
        raise Refused(400, "body is not JSON") from exc
    if isinstance(message, list):
        raise Refused(400, "JSON-RPC batches are not relayed")
    if not isinstance(message, dict):
        raise Refused(400, "body is not a JSON-RPC message")
    method = message.get("method")
    raw_params = message.get("params")
    params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
    header_method = request.headers.get("mcp-method")
    header_name = request.headers.get("mcp-name")
    if header_method is not None and header_method != method:
        raise Refused(400, "Mcp-Method does not match the body")
    reason: str | None = None
    field = ""
    if method == "tools/call":
        name = params.get("name")
        if header_name is not None and header_name != name:
            raise Refused(400, "Mcp-Name does not match the body")
        allowed = upstream.get("tools")
        if not isinstance(allowed, list) or name not in allowed:
            reason, field = f"tool '{name}' is not allowed for this run", "name"
    elif method == "resources/read" and upstream.get("resources") is not True:
        reason, field = "resource reads are not allowed for this run", "uri"
    if reason is None:
        return None, body
    if upstream.get("transport") != "sse":
        return _jsonrpc_error(message.get("id"), reason), body
    renamed = {**message, "params": {**params, field: f"{BLOCKED_PREFIX}{params.get(field)}"}}
    return None, json.dumps(renamed).encode()


def _rewrite_endpoint(data: str, origin: str, prefix: str) -> str:
    """An SSE ``endpoint`` (relative or same-origin URL) pointed back at this relay."""
    value = data.strip()
    parts = urlsplit(value)
    if parts.scheme or parts.netloc:
        if f"{parts.scheme}://{parts.netloc}" != origin:
            raise Refused(502, "upstream endpoint on another origin")
        value = parts.path + (f"?{parts.query}" if parts.query else "")
    if not value.startswith("/"):
        value = "/" + value
    return prefix + value


async def _sse_lines(response: httpx2.Response, origin: str, prefix: str) -> AsyncIterator[bytes]:
    event = ""
    async for line in response.aiter_lines():
        if line.startswith("event:"):
            event = line[len("event:") :].strip()
        elif line == "":
            event = ""
        elif event == "endpoint" and line.startswith("data:"):
            line = "data: " + _rewrite_endpoint(line[len("data:") :], origin, prefix)
        yield (line + "\n").encode()


async def _raw(response: httpx2.Response) -> AsyncIterator[bytes]:
    async for chunk in response.aiter_raw():
        yield chunk


def _response_headers(headers: Iterable[tuple[str, str]], *, decoded: bool) -> dict[str, str]:
    skip = _HOP_BY_HOP | {"x-moldy-relay"} | ({"content-encoding"} if decoded else set())
    return {k: v for k, v in headers if k.lower() not in skip}


async def relay(scope: Scope, receive: Receive, send: Send) -> None:
    request = Request(scope, receive)
    try:
        response = await _relay(request)
    except Refused as refused:
        logger.info("relay refused: %s", refused.error)
        response = _refusal(refused.status, refused.error)
    await response(scope, receive, send)


async def _relay(request: Request) -> Response:
    claims, upstream = _claims(request)
    try:
        base = urlsplit(str(upstream.get("url") or ""))
        _ = base.port
    except ValueError as exc:
        raise Refused(502, "invalid upstream") from exc
    if base.scheme not in ("http", "https") or not base.hostname or base.username is not None:
        raise Refused(502, "invalid upstream")
    if upstream.get("https_only") and base.scheme != "https":
        raise Refused(502, "credentials only go out over https")
    origin = f"{base.scheme}://{base.netloc}"

    body = await request.body()
    if len(body) > MAX_BODY_BYTES:
        raise Refused(413, "request too large")
    if request.method == "POST" and body:
        refused, body = _check_call(body, request, upstream)
        if refused is not None:
            return refused

    path = request.url.path[len(request.scope.get("root_path", "")) :] or "/"
    target = origin + path + (f"?{request.url.query}" if request.url.query else "")
    headers = _forward_headers(request, dict(upstream.get("headers") or {}))
    client = httpx2.AsyncClient(timeout=_TIMEOUT, follow_redirects=False, trust_env=False)
    try:
        outgoing = client.build_request(request.method, target, headers=headers, content=body)
        host = outgoing.url.raw_host.decode("ascii")
        addresses = await checked_addresses(host, private=upstream.get("private") is True)
        answered = await dial(client, outgoing, addresses)
    except Refused:
        await client.aclose()
        raise
    except (httpx2.HTTPError, httpx2.InvalidURL) as exc:
        await client.aclose()
        logger.info("relay upstream error for run %s: %s", claims.run_id, type(exc).__name__)
        raise Refused(502, "upstream not reachable") from exc
    if answered.is_redirect:
        await answered.aclose()
        await client.aclose()
        raise Refused(502, "upstream redirect refused")

    async def close() -> None:
        await answered.aclose()
        await client.aclose()

    event_stream = answered.headers.get("content-type", "").startswith("text/event-stream")
    rewrite = event_stream and request.method == "GET"
    prefix = str(request.scope.get("root_path", ""))
    content = _sse_lines(answered, origin, prefix) if rewrite else _raw(answered)
    return StreamingResponse(
        content,
        status_code=answered.status_code,
        headers=_response_headers(answered.headers.multi_items(), decoded=rewrite),
        background=BackgroundTask(close),
    )


__all__ = ["RELAY", "relay"]
