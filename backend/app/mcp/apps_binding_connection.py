"""Resolve an MCP App's current credential grant without accessing secret values."""

from collections.abc import Iterable, Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.connection_pins import pinned_profiles, run_profiles
from app.authz.private_actor import require_private_actor
from app.authz.run_decisions import fresh_run_decision_scope
from app.authz.scoping import private_scope_predicate
from app.credentials import connection_requirements as requirements
from app.credentials.company_use import company_credential_usable
from app.credentials.run_resolution import (
    CREDENTIAL_POLICY_COLUMNS,
    USABLE_STATUSES,
    RunCredentialResolver,
)
from app.credentials.run_subject import subject_for_caller
from app.exceptions import AppError
from app.mcp.apps_binding_store import AuthorizedBinding, McpAppsError
from app.models.credential import Credential


async def credential_for_context(db: AsyncSession, context: AuthorizedBinding) -> Credential | None:
    credential, _ = await connection_for_context(db, context)
    return credential


async def connection_for_context(
    db: AsyncSession, context: AuthorizedBinding
) -> tuple[Credential | None, UUID | None]:
    """Resolve the credential and its selected profile together, before opening it."""
    server, subject = context.server, context.binding.credential_subject_user_id
    org = context.org_context
    if subject != org.user_id:
        raise McpAppsError("mcp_app_not_found", "MCP App context was not found", 404)
    if server.credential_mode == "per_user":
        resolver = RunCredentialResolver(db, subject_for_caller(org, subject))
        with pinned_profiles(await run_profiles(db, context.run)):
            bound = await resolver.bound(server, "mcp_server", metadata_only=True)
        if bound is None:
            raise McpAppsError(
                "credential_binding_required",
                "connect your own account to this server",
                409,
                connection=_own_connection(context, resolver),
            )
        return bound, resolver.selected_profile("mcp_server", server.id)
    if server.credential_id is None:
        return None, None

    await require_private_actor(db, org)
    credential = await db.scalar(
        select(Credential)
        .options(CREDENTIAL_POLICY_COLUMNS)
        .where(
            Credential.id == server.credential_id,
            or_(
                and_(private_scope_predicate(Credential, org), Credential.is_system.is_(False)),
                and_(
                    Credential.scope == "tenant",
                    Credential.tenant_id == org.tenant_id,
                    Credential.user_id.is_(None),
                    Credential.org_id.is_(None),
                ),
            ),
        )
        .execution_options(autoflush=False, populate_existing=True)
    )
    if credential is not None and (
        credential.user_id == subject
        or await company_credential_usable(
            db, credential, user_id=subject, org_id=org.org_id, tenant_id=org.tenant_id
        )
    ):
        return credential, None
    raise McpAppsError("mcp_app_auth_unavailable", "MCP authentication is unavailable", 404)


def _own_connection(
    context: AuthorizedBinding, resolver: RunCredentialResolver
) -> tuple[dict[str, Any], ...]:
    """The requester's own connection for the host's card (card flag), classified as a run
    classifies it: ``missing`` to bind (none, or one to bind again), ``expired`` for their
    own bound credential that is not usable."""
    if not requirements.card_enabled():
        return ()
    return tuple(
        requirements.from_missing(
            resolver.connection_missing,
            {str(context.server.id): [context.origin_tool.name]},
            requester_user_id=context.org_context.user_id,
            phase="in_run",
        )
    )


def _viewer_connects(found: Iterable[Mapping[str, Any]]) -> bool:
    """Every requirement of a refusal is a connection the viewer makes themselves."""
    items = list(found)
    return (
        requirements.card_enabled()
        and bool(items)
        and all(
            item.get("fixable_by") == "me" and item.get("reason") in ("missing", "expired")
            for item in items
        )
    )


async def binding_connection_visible(db: AsyncSession, binding: AuthorizedBinding) -> bool:
    """Prove current connection eligibility without opening or refreshing credentials.

    With the card flag, a widget whose only refusal is a connection the viewer makes
    themselves (their per-user binding, their own credential that is not usable) stays,
    and its result answers with the requirement for the host's card (5-A3)."""
    with db.no_autoflush, fresh_run_decision_scope(consistency="HIGHER_CONSISTENCY") as decisions:
        try:
            credential = await credential_for_context(db, binding)
            if credential is None:
                return binding.server.credential_mode == "none"
            if credential.status not in USABLE_STATUSES:
                return requirements.card_enabled() and (
                    credential.user_id == binding.org_context.user_id
                )
            if decisions.answers:
                proved = (credential.id, credential.user_id)
                decisions.seal()
                current = await credential_for_context(db, binding)
                return (
                    current is not None
                    and current.status in USABLE_STATUSES
                    and (current.id, current.user_id) == proved
                )
            return True
        except McpAppsError as refused:
            return _viewer_connects(refused.connection)
        except AppError:
            return False
