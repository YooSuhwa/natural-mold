from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Protocol

from fastapi import Depends, Request
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent_api.security import parse_api_key, verify_secret
from app.agent_api.service import utc_now_naive
from app.authz.api_key_actor import resolve_api_key_actor
from app.authz.org_context import OrgContext
from app.database import platform_scope
from app.dependencies import get_db
from app.exceptions import AppError, ForbiddenError
from app.models.agent_api import AgentApiKey, AgentApiKeyDeployment
from app.tenancy.session_binding import bind_company_once


class TenantOwner(Protocol):
    """Who an accepted run belongs to (a job's context)."""

    tenant_id: uuid.UUID
    org_id: uuid.UUID
    actor_id: uuid.UUID | None


@dataclass(frozen=True)
class ApiKeyPrincipal:
    key: AgentApiKey
    user_id: uuid.UUID
    context: OrgContext

    @property
    def key_id(self) -> uuid.UUID:
        return self.key.id

    def require_scope(self, scope: str) -> None:
        if scope not in set(self.key.scopes or []):
            raise ForbiddenError(
                "AGENT_API_SCOPE_REQUIRED",
                f"API key requires '{scope}' scope",
            )


def _extract_api_key(request: Request) -> str | None:
    auth = request.headers.get("authorization") or request.headers.get("Authorization")
    if auth and auth.lower().startswith("bearer "):
        return auth[7:].strip() or None
    header = request.headers.get("x-api-key") or request.headers.get("X-Api-Key")
    if header:
        return header.strip() or None
    return None


# Runtime authorization needs the link IDs. Only the selected deployment supplies
# execution settings. Management uses its own loader to display every linked agent.
_KEY_GRANT_LINKS = selectinload(AgentApiKey.deployment_links).raiseload(
    AgentApiKeyDeployment.deployment
)


async def _bind_key_company(db: AsyncSession, key_id: str) -> None:
    """I-06: the key id (public half) picks the company; the secret is verified inside it.

    Company only: an unverified key never lends its owner's identity to the session.
    """
    async with platform_scope(db, "agent_api.key_lookup"):
        tenant_id = await db.scalar(
            select(AgentApiKey.tenant_id).where(AgentApiKey.key_id == key_id)
        )
    if tenant_id is not None:
        await bind_company_once(db, tenant_id, None)


async def get_api_key_principal(
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> ApiKeyPrincipal:
    raw = _extract_api_key(request)
    if not raw:
        raise AppError(
            code="AGENT_API_KEY_REQUIRED",
            message="Agent API key is required",
            status=401,
        )
    parsed = parse_api_key(raw)
    if parsed is None:
        raise AppError(
            code="AGENT_API_KEY_INVALID",
            message="Agent API key is invalid",
            status=401,
        )
    key_id, secret = parsed
    with db.no_autoflush:
        await _bind_key_company(db, key_id)
        result = await db.execute(
            select(AgentApiKey)
            .where(AgentApiKey.key_id == key_id)
            .options(_KEY_GRANT_LINKS)
            .execution_options(populate_existing=True, autoflush=False)
        )
        key = result.scalar_one_or_none()
        if key is None or not verify_secret(key_id, secret, key.key_hash):
            raise AppError(
                code="AGENT_API_KEY_INVALID",
                message="Agent API key is invalid",
                status=401,
            )
        context = await resolve_api_key_actor(db, key)
    now = utc_now_naive()
    key.last_used_at = now
    key.usage_count += 1
    await db.commit()
    return ApiKeyPrincipal(key=key, user_id=key.user_id, context=context)


async def refresh_api_key_principal(
    db: AsyncSession, principal: ApiKeyPrincipal
) -> ApiKeyPrincipal:
    """Detached preparation reloads revocation, grants and the account/membership graph."""
    with db.no_autoflush:
        key = await db.scalar(
            select(AgentApiKey)
            .where(AgentApiKey.id == principal.key_id)
            .options(_KEY_GRANT_LINKS)
            .execution_options(populate_existing=True, autoflush=False)
        )
        if key is None or (key.user_id, key.org_id, key.tenant_id) != (
            principal.user_id,
            principal.context.org_id,
            principal.context.tenant_id,
        ):
            raise AppError("AGENT_API_KEY_INVALID", "Agent API key is invalid", 401)
        context = await resolve_api_key_actor(db, key)
        return ApiKeyPrincipal(key=key, user_id=key.user_id, context=context)


async def stored_api_key_principal(
    db: AsyncSession, key_id: uuid.UUID, owner: TenantOwner
) -> ApiKeyPrincipal:
    """The principal of an accepted run, for the worker that executes it: the key is read
    again (revocation, expiry, grants) and must still belong to the run's owner."""
    with db.no_autoflush:
        key = await db.scalar(
            select(AgentApiKey)
            .where(AgentApiKey.id == key_id)
            .options(_KEY_GRANT_LINKS)
            .execution_options(populate_existing=True, autoflush=False)
        )
        if key is None or (key.user_id, key.org_id, key.tenant_id) != (
            owner.actor_id,
            owner.org_id,
            owner.tenant_id,
        ):
            raise AppError("AGENT_API_KEY_INVALID", "Agent API key is invalid", 401)
        context = await resolve_api_key_actor(db, key)
        return ApiKeyPrincipal(key=key, user_id=key.user_id, context=context)
