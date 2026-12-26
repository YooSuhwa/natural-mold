from __future__ import annotations

import hashlib
import hmac
import json
from contextvars import ContextVar
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from app.agent_runtime.mcp_destination import transport_credentialed
from app.mcp import sdk
from app.security.key_provider import get_active_key

active_run_id: ContextVar[str | None] = ContextVar("moldy_mcp_run_id", default=None)


SUBSTITUTE_CONFIG = "mcp_connection_substitute"
"""Key of a connection substitute's entry among the MCP configs: the left-out server's
requirement (internal form) the substitute's call asks for (3-4)."""


def _url_to_server_key(url: str) -> str:
    """Match old checkpoint identities across processes without revealing URL credentials."""
    parts = urlsplit(url)
    userinfo, _, host = parts.netloc.rpartition("@")
    path, semicolon, params = parts.path.rstrip("/").partition(";")
    if userinfo or semicolon or parts.query:
        secret = json.dumps([userinfo, params, parts.query]).encode()
        digest = hmac.digest(get_active_key().raw, b"moldy:mcp-server-key:v1\0" + secret, "sha256")
        host = f"{digest.hex()[:16]}@{host}"
    return f"{parts.scheme}://{host}{path}"


def checkpoint_server_key(config: dict[str, Any]) -> str:
    """One connection. An SSE one is marked; the other keys stay as saved runs name them."""
    headers = transport_headers(config)
    material = json.dumps(headers, sort_keys=True).encode()
    headers_digest = (
        hmac.digest(get_active_key().raw, b"moldy:mcp-server-headers:v1\0" + material, "sha256")
        if headers
        else hashlib.sha256(material).digest()
    ).hex()[:8]
    key = f"{_url_to_server_key(config['mcp_server_url'])}|{headers_digest}"
    return f"{key}|sse" if config.get("mcp_server_transport") == "sse" else key


def transport_headers(config: dict[str, Any]) -> dict[str, str]:
    auth = config.get("auth_config") or {}
    return config.get("mcp_transport_headers") or auth.get("headers") or {}


def connection_for(config: dict[str, Any], *, tools: list[str]) -> dict[str, Any]:
    return {
        "transport": config.get("mcp_server_transport") or "streamable_http",
        "url": config["mcp_server_url"],
        "headers": transport_headers(config) or None,
        "credentialed": transport_credentialed(config) or bool(config.get("credential_id")),
        "identity": {
            field: config.get(field)
            for field in ("user_id", "tenant_id", "org_id", "agent_id", "run_id")
        },
        "tools": tools,
    }


def _uuid(value: Any) -> UUID | None:
    try:
        return UUID(str(value)) if value else None
    except ValueError:
        return None


def server_scope(connection: dict[str, Any]) -> sdk.GatewayScope:
    identity = connection.get("identity") or {}
    return sdk.GatewayScope(
        tools=tuple(sorted(connection.get("tools") or ())),
        actor_id=_uuid(identity.get("user_id")),
        tenant_id=_uuid(identity.get("tenant_id")),
        org_id=_uuid(identity.get("org_id")),
        agent_id=_uuid(identity.get("agent_id")),
        run_id=_uuid(active_run_id.get() or identity.get("run_id")),
    )


def server_transport(config: dict[str, Any]) -> Any:
    return sdk.http_transport(
        str(config.get("transport") or "streamable_http"),
        str(config["url"]),
        config.get("headers") or None,
        credentialed=bool(config.get("credentialed")),
        scope=server_scope(config),
    )
