from __future__ import annotations

import socket
from typing import Any
from unittest.mock import AsyncMock

import httpx
import httpx2
import pytest
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from moldy_mcp_runtime import relay
from tests.conftest import relay_token, serve


def _resolves_to(monkeypatch: pytest.MonkeyPatch, *addresses: str) -> None:
    infos = [(socket.AF_INET, socket.SOCK_STREAM, 0, "", (one, 0)) for one in addresses]
    monkeypatch.setattr(relay.anyio, "getaddrinfo", AsyncMock(return_value=infos))


@pytest.mark.parametrize(
    "address",
    [
        "127.0.0.1",
        "10.0.0.1",
        "172.16.1.1",
        "192.168.1.1",
        "::1",
        "fd00::1",
        "169.254.0.1",
        "168.63.129.16",
    ],
)
async def test_private_destination_is_not_relayed(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _resolves_to(monkeypatch, address)
    with pytest.raises(relay.Refused, match="upstream address blocked"):
        await relay.checked_addresses("synthetic.test")


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "::1", "fd00::1", "8.8.4.4", "64:ff9b::a00:1", "::ffff:10.0.0.1"],
)
async def test_an_exempt_host_is_dialed_at_its_private_address(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _resolves_to(monkeypatch, address, address)
    assert await relay.checked_addresses("mcp.corp.test", private=True) == [address]


@pytest.mark.parametrize(
    "address",
    [
        "169.254.169.254",
        "::ffff:169.254.169.254",
        "64:ff9b::a9fe:a9fe",
        "2002:a9fe:a9fe::1",
        "64:ff9b:1::a9fe:a9fe",
        "::a9fe:a9fe",
        "::ffff:0:a9fe:a9fe",
        "2001:0:808:808::5601:5601",
        "fd00:ec2::254",
        "fd00:ec2::23",
        "fd20:ce::254",
        "100.100.100.200",
        "168.63.129.16",
        "192.0.0.192",
        "fe80::1",
        "0.0.0.0",
        "::",
        "ff02::1",
    ],
)
async def test_an_exemption_does_not_open_metadata_or_link_local_addresses(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    _resolves_to(monkeypatch, address)
    with pytest.raises(relay.Refused, match="upstream address blocked"):
        await relay.checked_addresses("mcp.corp.test", private=True)


async def test_only_a_wholly_public_destination_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _resolves_to(monkeypatch, "8.8.4.4", "192.168.1.10")
    with pytest.raises(relay.Refused, match="upstream address blocked"):
        await relay.checked_addresses("synthetic.test")


async def test_a_name_with_many_addresses_does_not_make_the_wait_longer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    listed = [f"8.8.8.{number}" for number in range(1, 201)]
    _resolves_to(monkeypatch, *listed)
    assert await relay.checked_addresses("synthetic.test") == listed[:4]
    _resolves_to(monkeypatch, *listed, "192.168.1.10")
    with pytest.raises(relay.Refused, match="upstream address blocked"):
        await relay.checked_addresses("synthetic.test")


async def test_both_kinds_of_address_are_among_the_few_to_try(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    six = [f"2606:4700::{number}" for number in range(1, 9)]
    _resolves_to(monkeypatch, *six, "8.8.8.8", "8.8.4.4", "1.1.1.1")
    assert await relay.checked_addresses("synthetic.test") == [six[0], "8.8.8.8", six[1], "8.8.4.4"]
    _resolves_to(monkeypatch, "8.8.8.8", *six)
    assert await relay.checked_addresses("synthetic.test") == ["8.8.8.8", *six[:3]]


async def test_relay_dials_the_checked_address_with_the_original_https_name() -> None:
    dialed: list[httpx2.Request] = []

    async def answer(request: httpx2.Request) -> httpx2.Response:
        dialed.append(request)
        return httpx2.Response(200)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        sent = client.build_request("GET", "https://example.test:8443/mcp?mode=list")
        await relay.dial(client, sent, ["8.8.4.4"])
    [request] = dialed
    assert request.url.host == "8.8.4.4"
    assert request.url.path == "/mcp"
    assert request.url.query == b"mode=list"
    assert request.headers["host"] == "example.test:8443"
    assert request.extensions["sni_hostname"] == "example.test"


@pytest.mark.parametrize("addresses", [["::1", "127.0.0.1"], ["127.0.0.1", "::1"]])
def test_a_server_is_reached_at_whichever_address_it_listens_on(
    runtime_url: str, monkeypatch: pytest.MonkeyPatch, addresses: list[str]
) -> None:
    received: list[tuple[str, Any]] = []

    async def answer(request: Request) -> JSONResponse:
        received.append((request.headers["host"], await request.json()))
        return JSONResponse({"jsonrpc": "2.0", "id": "one", "result": {}})

    message = {"jsonrpc": "2.0", "id": "one", "method": "tools/list", "params": {}}
    with serve(Starlette(routes=[Route("/mcp", answer, methods=["POST"])])) as url:
        port = url.rsplit(":", 1)[1]
        token = relay_token({"url": f"http://localhost:{port}/mcp", "tools": [], "private": True})
        _resolves_to(monkeypatch, *addresses)
        reply = httpx.post(
            f"{runtime_url}/relay/mcp", headers={"Authorization": f"Bearer {token}"}, json=message
        )
    assert reply.status_code == 200, reply.text
    assert received == [(f"localhost:{port}", message)]


async def test_a_request_that_was_sent_is_not_sent_to_another_address() -> None:
    dialed: list[str] = []

    async def answer(request: httpx2.Request) -> httpx2.Response:
        dialed.append(request.url.host)
        raise httpx2.ReadError("closed", request=request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(answer)) as client:
        request = client.build_request("POST", "https://mcp.corp.test/mcp", content=b"{}")
        with pytest.raises(httpx2.ReadError):
            await relay.dial(client, request, ["8.8.4.4", "8.8.8.8"])
    assert dialed == ["8.8.4.4"]


async def test_the_reason_of_the_last_address_is_reported() -> None:
    dialed: list[tuple[str, float]] = []

    async def refuse(request: httpx2.Request) -> httpx2.Response:
        dialed.append((request.url.host, request.extensions["timeout"]["connect"]))
        raise httpx2.ConnectTimeout(request.url.host, request=request)

    async with httpx2.AsyncClient(transport=httpx2.MockTransport(refuse), timeout=30) as client:
        request = client.build_request("GET", "https://mcp.corp.test/mcp")
        with pytest.raises(httpx2.ConnectTimeout, match="8.8.8.8"):
            await relay.dial(client, request, ["8.8.4.4", "8.8.8.8"])
    assert dialed == [("8.8.4.4", 5), ("8.8.8.8", 30)]


def test_a_signed_local_destination_is_still_refused_by_the_standard_runtime(
    runtime_url: str,
) -> None:
    token = relay_token(
        {"url": runtime_url + "/mcp", "transport": "streamable_http", "tools": ["list"]}
    )
    reply = httpx.post(
        f"{runtime_url}/relay/mcp",
        headers={"Authorization": f"Bearer {token}"},
        json={"jsonrpc": "2.0", "id": "one", "method": "tools/list", "params": {}},
    )
    assert reply.status_code == 502
    assert reply.json() == {"error": "upstream address blocked"}
    assert reply.headers["X-Moldy-Relay"] == "refused"
