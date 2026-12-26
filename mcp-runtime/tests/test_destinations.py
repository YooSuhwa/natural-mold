from __future__ import annotations

import socket
from unittest.mock import AsyncMock

import httpx
import httpx2
import pytest

from moldy_mcp_runtime import relay
from tests.conftest import relay_token


@pytest.mark.parametrize(
    "address",
    ["127.0.0.1", "10.0.0.1", "172.16.1.1", "192.168.1.1", "::1", "fd00::1", "169.254.0.1"],
)
async def test_private_destination_is_not_relayed(
    monkeypatch: pytest.MonkeyPatch, address: str
) -> None:
    info = (socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 0))
    monkeypatch.setattr(relay.anyio, "getaddrinfo", AsyncMock(return_value=[info]))
    with pytest.raises(relay.Refused, match="upstream address blocked"):
        await relay.checked_destination("synthetic.test")


async def test_only_a_wholly_public_destination_is_accepted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    addresses = [
        (socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 0))
        for address in ("8.8.4.4", "192.168.1.10")
    ]
    monkeypatch.setattr(relay.anyio, "getaddrinfo", AsyncMock(return_value=addresses))
    with pytest.raises(relay.Refused, match="upstream address blocked"):
        await relay.checked_destination("synthetic.test")


async def test_relay_dials_the_checked_address_with_the_original_https_name(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    address = "8.8.4.4"
    info = (socket.AF_INET, socket.SOCK_STREAM, 0, "", (address, 0))
    monkeypatch.setattr(relay.anyio, "getaddrinfo", AsyncMock(return_value=[info]))
    request = httpx2.Request("GET", "https://example.test:8443/mcp?mode=list")
    await relay.pin_destination(request)
    assert request.url.host == address
    assert request.url.path == "/mcp"
    assert request.url.query == b"mode=list"
    assert request.headers["host"] == "example.test:8443"
    assert request.extensions["sni_hostname"] == "example.test"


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
