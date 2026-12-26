"""I-06: the OAuth callback's state row picks the request session's company.

The callback is a public route without an org context. The live state row and
its credential's company are read in one platform-scope query; only when the
state is valid (known, unconsumed, unexpired) is the session bound to that
company as the user who started the flow. An unknown state leaves it unbound.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.connection_scope import external_callback_owner
from app.database import platform_scope
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.credential_oauth_state import CredentialOAuthState
from app.tenancy.session_binding import bind_company_once


async def live_callback_state(
    db: AsyncSession,
    state_hash: str,
    now: datetime,
    *,
    origin: Literal["credential", "connection"] = "credential",
) -> CredentialOAuthState | None:
    async with platform_scope(db, "oauth.callback_state"):
        if origin == "connection":
            query = (
                select(CredentialOAuthState, ConnectionProfile.tenant_id)
                .join(ConnectionProfile, ConnectionProfile.id == CredentialOAuthState.profile_id)
                .where(external_callback_owner())
            )
        else:
            query = select(CredentialOAuthState, Credential.tenant_id).join(
                Credential, Credential.id == CredentialOAuthState.credential_id
            )
        found = (
            await db.execute(
                query.where(
                    CredentialOAuthState.origin == origin,
                    CredentialOAuthState.state_hash == state_hash,
                    CredentialOAuthState.consumed_at.is_(None),
                    CredentialOAuthState.expires_at > now,
                ).with_for_update(of=CredentialOAuthState)
            )
        ).one_or_none()
    pending = None if found is None else found[0]
    tenant_id = None if found is None else found[1]
    if pending is not None and tenant_id is not None:
        await bind_company_once(db, tenant_id, pending.user_id)
    return pending
