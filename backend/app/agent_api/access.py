"""Fresh private deployment boundaries for request and detached Agent API work."""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.agent_api.dependencies import ApiKeyPrincipal, refresh_api_key_principal
from app.authz.agent_api_access import require_can_deploy
from app.authz.agent_api_scope import private_api_key_predicate, private_deployment_predicate
from app.authz.api_key_actor import validate_api_key_times
from app.authz.private_actor import PrivateResourceActor, private_actor_is_current
from app.exceptions import AppError, ForbiddenError, NotFoundError
from app.models.agent_api import AgentApiKey, AgentApiKeyDeployment, AgentDeployment


@dataclass(frozen=True, slots=True)
class AuthorizedDeployment:
    principal: ApiKeyPrincipal
    deployment: AgentDeployment


def require_deployment_scope(
    principal: ApiKeyPrincipal, deployment: AgentDeployment, scope: str
) -> None:
    principal.require_scope(scope)
    if scope == "stream" and not deployment.allow_streaming:
        raise ForbiddenError("AGENT_API_STREAM_DISABLED", "streaming is disabled")
    if scope == "background" and not deployment.allow_background:
        raise ForbiddenError("AGENT_API_BACKGROUND_DISABLED", "background is disabled")


def ensure_key_can_access_deployment(
    principal: ApiKeyPrincipal, deployment: AgentDeployment
) -> None:
    if (deployment.user_id, deployment.org_id, deployment.tenant_id) != (
        principal.user_id,
        principal.context.org_id,
        principal.context.tenant_id,
    ):
        raise NotFoundError("AGENT_DEPLOYMENT_NOT_FOUND", "deployment not found")
    if principal.key.allow_all_deployments:
        return
    allowed = {link.deployment_id for link in principal.key.deployment_links}
    if deployment.id not in allowed:
        raise NotFoundError("AGENT_DEPLOYMENT_NOT_FOUND", "deployment not found")


async def authorize_deployment(
    db: AsyncSession, principal: ApiKeyPrincipal, deployment_id: UUID, *, current: bool = False
) -> AuthorizedDeployment:
    """``current``: the caller loaded ``principal`` in this transaction, just now."""
    if not current:
        principal = await refresh_api_key_principal(db, principal)
    deployment = await db.scalar(
        select(AgentDeployment)
        .where(
            AgentDeployment.id == deployment_id,
            AgentDeployment.status == "active",
            private_deployment_predicate(principal.context),
        )
        .options(selectinload(AgentDeployment.agent))
        .execution_options(populate_existing=True, autoflush=False)
    )
    if deployment is None:
        raise NotFoundError("AGENT_DEPLOYMENT_NOT_FOUND", "deployment not found")
    ensure_key_can_access_deployment(principal, deployment)
    await require_can_deploy(
        principal.context,
        deployment.agent_id,
        not_found=NotFoundError("AGENT_DEPLOYMENT_NOT_FOUND", "deployment not found"),
        opaque=True,
    )
    return AuthorizedDeployment(principal=principal, deployment=deployment)


async def require_stream_grant(
    db: AsyncSession, principal: ApiKeyPrincipal, deployment_id: UUID
) -> None:
    """Whether the key may still read this deployment's stream, in two statements.

    ``authorize_deployment`` loads what a run is built from: the key's deployments and
    their agents. A reader that only passes on frames a worker stored asks the same
    questions of the same rows without loading them, once for every batch it delivers:
    the key (owner, revocation, expiry, scope, deployment links), the deployment (active,
    in the key's scope, streaming allowed) and its agent, and the owner's account and
    memberships. It refuses with the errors ``authorize_deployment`` and
    ``require_deployment_scope`` refuse with.
    """
    context = principal.context
    deployment_in_scope = and_(
        AgentDeployment.id == deployment_id,
        AgentDeployment.status == "active",
        private_deployment_predicate(context),
    )
    linked = (
        select(AgentApiKeyDeployment.api_key_id)
        .where(
            AgentApiKeyDeployment.api_key_id == AgentApiKey.id,
            AgentApiKeyDeployment.deployment_id == deployment_id,
        )
        .exists()
    )
    invalid = AppError("AGENT_API_KEY_INVALID", "Agent API key is invalid", 401)
    not_found = NotFoundError("AGENT_DEPLOYMENT_NOT_FOUND", "deployment not found")
    with db.no_autoflush:
        row = (
            await db.execute(
                select(
                    AgentApiKey.user_id,
                    AgentApiKey.org_id,
                    AgentApiKey.tenant_id,
                    AgentApiKey.revoked_at,
                    AgentApiKey.expires_at,
                    AgentApiKey.scopes,
                    AgentApiKey.allow_all_deployments,
                    private_api_key_predicate(context).label("key_in_scope"),
                    linked.label("linked"),
                    AgentDeployment.agent_id,
                    AgentDeployment.allow_streaming,
                )
                .select_from(AgentApiKey)
                .outerjoin(AgentDeployment, deployment_in_scope)
                .where(AgentApiKey.id == principal.key_id)
            )
        ).first()
    owner = PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
    if row is None or (row.user_id, row.org_id, row.tenant_id) != (
        owner.user_id,
        owner.org_id,
        owner.tenant_id,
    ):
        raise invalid
    validate_api_key_times(row.revoked_at, row.expires_at)
    if not row.key_in_scope or not await private_actor_is_current(db, owner):
        raise invalid
    if row.agent_id is None or not (row.allow_all_deployments or row.linked):
        raise not_found
    await require_can_deploy(context, row.agent_id, not_found=not_found, opaque=True)
    if "stream" not in set(row.scopes or []):
        raise ForbiddenError("AGENT_API_SCOPE_REQUIRED", "API key requires 'stream' scope")
    if not row.allow_streaming:
        raise ForbiddenError("AGENT_API_STREAM_DISABLED", "streaming is disabled")
