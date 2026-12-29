"""Required scope and typed inputs for credential mutation/read boundaries."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from typing import Literal, assert_never
from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.denials import permission_required
from app.authz.org_context import OrgContext
from app.authz.platform_scope import PlatformScope
from app.authz.private_actor import PrivateResourceActor, resolve_private_actor
from app.authz.scoping import org_scoped, private_scoped
from app.credentials.personal import is_personal_definition
from app.error_codes import credential_not_found
from app.models.credential import Credential
from app.services.tenants.versioning import bump_timestamp, require_current_version


@dataclass(frozen=True, slots=True)
class CredentialEditScope:
    """The one row on which OpenFGA allowed ``caller`` ``credential#can_edit``, owned or not."""

    credential_id: UUID
    caller: OrgContext


type CredentialScope = OrgContext | PlatformScope | CredentialEditScope


@dataclass(frozen=True, slots=True)
class CredentialPatch:
    credential_id: UUID
    actor_user_id: UUID
    name: str | None = None
    data: Mapping[str, JsonValue] | None = None
    merge_data: bool = False
    is_shared: bool | None = None
    status: Literal["active", "disabled", "expired"] | None = None
    source: str = "api"
    expires_on: date | None | Literal["unchanged"] = "unchanged"


@dataclass(frozen=True, slots=True)
class CredentialTestRecord:
    credential_id: UUID
    actor_user_id: UUID
    result: Mapping[str, JsonValue]
    source: str = "api"


@dataclass(frozen=True, slots=True)
class CredentialAuditQuery:
    credential_id: UUID
    limit: int = 50


def accept_credential_version(credential: Credential, if_match: str | None) -> None:
    """Compare the locked row, including when the only change is an org assignment."""
    require_current_version(credential.updated_at, if_match)
    credential.updated_at = bump_timestamp(credential.updated_at).replace(tzinfo=None)


def require_actor(context: CredentialScope, actor_user_id: UUID) -> None:
    """The recorded actor is the member whose scope opens the row."""
    member = context.caller if isinstance(context, CredentialEditScope) else context
    if isinstance(member, OrgContext) and actor_user_id != member.user_id:
        raise credential_not_found()


def manages_for_owner(credential: Credential, context: CredentialScope) -> bool:
    return isinstance(context, CredentialEditScope) and credential.user_id != context.caller.user_id


async def load_scoped_credential(
    db: AsyncSession, credential_id: UUID, context: CredentialScope, *, for_update: bool = True
) -> Credential:
    query = select(Credential).where(Credential.id == credential_id)
    if for_update:
        query = query.with_for_update()
    match context:
        case OrgContext():
            await resolve_private_actor(
                db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
            )
            query = private_scoped(query, Credential, context).where(
                Credential.is_system.is_(False)
            )
        case CredentialEditScope(credential_id=decided_id, caller=caller):
            await resolve_private_actor(
                db, PrivateResourceActor(caller.user_id, caller.org_id, caller.tenant_id)
            )
            query = org_scoped(query, Credential, caller).where(
                Credential.id == decided_id, Credential.is_system.is_(False)
            )
        case PlatformScope():
            query = query.where(
                Credential.is_system.is_(True),
                Credential.user_id.is_(None),
                Credential.org_id.is_(None),
                Credential.tenant_id.is_(None),
                Credential.scope == "platform",
            )
        case unreachable:
            assert_never(unreachable)
    credential = await db.scalar(query.execution_options(populate_existing=True))
    if credential is None:
        raise credential_not_found()
    if manages_for_owner(credential, context) and is_personal_definition(credential.definition_key):
        raise permission_required("can_edit", request_access=False)
    return credential
