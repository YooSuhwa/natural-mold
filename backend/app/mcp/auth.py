"""Credential resolution for MCP connections.

An expired OAuth token is refreshed in its own transaction (1-3) by
``app.credentials.oauth_refresh``, which built-in OAuth tools share (3-5); this module
turns its outcome into the connection's headers.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials.interpolation import resolve_deep
from app.credentials.oauth_refresh import resolve_oauth_credential
from app.credentials.registry import registry
from app.models.credential import Credential

TRANSIENT_ERROR = "일시적으로 연결할 수 없음"
UNUSABLE_ERROR = "이 자격증명은 비활성 또는 만료 상태라 사용할 수 없어요."


@dataclass(frozen=True)
class ResolvedMcpAuth:
    credentials: dict[str, Any] | None
    headers: dict[str, str]
    error: str | None = None
    status: str | None = None
    tenant_key_pending: bool = False
    credential_id: uuid.UUID | None = None
    connection_revision: str | None = None
    profile_id: uuid.UUID | None = None


def _definition_headers(definition_key: str, credentials: dict[str, Any]) -> dict[str, str]:
    definition = registry.get(definition_key)
    if definition is None or definition.authenticate is None:
        return {}
    raw_headers = definition.authenticate.properties.get("headers", {})
    if not isinstance(raw_headers, dict):
        return {}
    resolved = resolve_deep(raw_headers, credentials)
    return {str(k): str(v) for k, v in resolved.items() if v is not None}


def _resolve_static_headers(
    static_headers: dict[str, Any] | None,
    credentials: dict[str, Any],
) -> dict[str, str]:
    if not static_headers:
        return {}
    resolved = resolve_deep(dict(static_headers), credentials)
    return {str(k): str(v) for k, v in resolved.items() if v is not None}


def connection_headers(
    definition_key: str, static_headers: dict[str, Any] | None, credentials: dict[str, Any]
) -> dict[str, str]:
    """The headers a run's connection sends with ``credentials``: the server's
    ``static_headers`` filled in from them, then the credential definition's own.

    An HTTP API key goes into the header that the credential names, unless the server
    already fills that header, for example with a prefix before the key."""
    headers = _resolve_static_headers(static_headers, credentials)
    if definition_key == "http_api_key" and credentials.get("api_key"):
        name = str(credentials.get("header_name") or "X-API-Key")
        same = [key for key in headers if key.lower() == name.lower()]
        if not any(headers[key].strip() for key in same):
            for key in same:
                del headers[key]
            headers[name] = str(credentials["api_key"])
    headers.update(_definition_headers(definition_key, credentials))
    return headers


async def resolve_mcp_auth(
    db: AsyncSession,
    *,
    credential_id: uuid.UUID | None,
    user_id: uuid.UUID | None,
    static_headers: dict[str, Any] | None = None,
) -> ResolvedMcpAuth:
    if credential_id is None:
        return ResolvedMcpAuth(
            credentials=None,
            headers=_resolve_static_headers(static_headers, {}),
        )

    stmt = select(Credential).where(Credential.id == credential_id)
    if user_id is not None:
        stmt = stmt.where(Credential.user_id == user_id)
    credential = (await db.execute(stmt)).scalar_one_or_none()
    if credential is None:
        return ResolvedMcpAuth(
            credentials=None,
            headers={},
            error="credential not found",
            status="credential_not_found",
        )

    resolved = await resolve_oauth_credential(db, credential)
    if resolved.status == "transient":
        return ResolvedMcpAuth(
            credentials=None,
            headers={},
            error=TRANSIENT_ERROR,
            status="transient",
            tenant_key_pending=resolved.tenant_key_pending,
        )
    data = resolved.values
    if data is None:
        return ResolvedMcpAuth(
            credentials=None,
            headers={},
            error=UNUSABLE_ERROR if resolved.status == "unusable" else resolved.error,
            status=resolved.status,
        )

    headers = connection_headers(credential.definition_key, static_headers, data)
    return ResolvedMcpAuth(
        credentials=data,
        headers=headers,
        credential_id=credential.id,
        connection_revision=credential.connection_revision,
    )


__all__ = [
    "ResolvedMcpAuth",
    "connection_headers",
    "resolve_mcp_auth",
]
