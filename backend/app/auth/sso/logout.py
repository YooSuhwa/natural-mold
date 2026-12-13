"""Optional provider logout, after the local session has been closed."""

import asyncio
import hashlib
import json
import logging
from urllib.parse import urlencode, urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.sso import oidc, state
from app.auth.sso.session_gate import sso_method
from app.config import settings
from app.models.login_session import LoginSession
from app.models.organization import Tenant
from app.models.organization_identity import SsoConnection

logger = logging.getLogger(__name__)


def config_hash(connection: SsoConnection) -> str | None:
    if connection.protocol != "oidc" or not connection.client_id:
        return None
    value = json.dumps(
        [connection.issuer, connection.client_id], ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(value.encode()).hexdigest()


def _origin(value: str):
    parsed = urlsplit(value)
    if (
        parsed.scheme != "https"
        or not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.fragment
        or "\\" in value
        or any(c.isspace() or ord(c) < 32 for c in value)
    ):
        raise ValueError("Invalid provider address")
    return parsed.hostname, parsed.port or 443


async def provider_logout_url(db: AsyncSession, user_id: UUID, sid: UUID | None) -> str | None:
    if not sid or not settings.sso_enabled:
        return None
    try:
        result = (
            await db.execute(
                select(LoginSession, SsoConnection)
                .join(SsoConnection, LoginSession.sso_connection_id == SsoConnection.id)
                .join(Tenant, SsoConnection.tenant_id == Tenant.id)
                .where(
                    LoginSession.id == sid,
                    LoginSession.user_id == user_id,
                    LoginSession.revoke_reason == "logout",
                    LoginSession.revoked_at.is_not(None),
                    SsoConnection.protocol == "oidc",
                    SsoConnection.status == "active",
                    SsoConnection.idp_logout_enabled.is_(True),
                    Tenant.status == "active",
                )
                .execution_options(populate_existing=True)
            )
        ).one_or_none()
        if not result:
            return None
        session, connection = result
        if (
            not connection.client_id
            or session.auth_method != sso_method(connection.tenant_id)
            or not session.oidc_config_hash
            or session.oidc_config_hash != config_hash(connection)
        ):
            return None
        issuer, client = connection.issuer, connection.client_id
        await db.rollback()  # release the read transaction before discovery
        redirect = state.frontend_url("/login")
        _origin(redirect)
        origin = _origin(issuer)
        async with asyncio.timeout(3):
            provider = await oidc.discover(issuer)
        endpoint = provider.end_session_endpoint
        if (
            not endpoint
            or provider.issuer != issuer
            or _origin(endpoint) != origin
            or "?" in endpoint
        ):
            return None
        return (
            endpoint + "?" + urlencode({"client_id": client, "post_logout_redirect_uri": redirect})
        )
    except Exception:
        logger.warning("Provider logout unavailable after local logout")
        return None
