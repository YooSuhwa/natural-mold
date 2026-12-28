from __future__ import annotations

from contextvars import ContextVar
from typing import Any
from uuid import UUID

from app.agent_runtime.mcp_destination import transport_credentialed
from app.mcp import sdk

active_run_id: ContextVar[str | None] = ContextVar("moldy_mcp_run_id", default=None)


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
