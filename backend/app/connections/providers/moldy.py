"""Use Moldy's existing credential store and OAuth flow for a local connection."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.resource_gate import CREDENTIAL, gate_row
from app.authz.service import AuthzService
from app.credentials import oauth_service
from app.credentials import service as credentials
from app.credentials.creation import CredentialCreation
from app.credentials.domain import CredentialDefinition
from app.credentials.field import FieldDef, FieldKind
from app.credentials.mutation_scope import CredentialPatch
from app.credentials.registry import registry
from app.credentials.validation import require_credential_use
from app.exceptions import ConflictError, NotFoundError, ValidationError
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.schemas.credential import CredentialFieldSchema

from ..contracts import (
    Capability,
    Completed,
    ConnectionProvider,
    HeaderAccount,
    Kind,
    Owner,
    Profile,
    Start,
    Status,
    Unsupported,
)


@dataclass(frozen=True, slots=True)
class LocalOwner(Owner):
    db: AsyncSession = field(repr=False)
    context: OrgContext = field(repr=False)
    profile: ConnectionProfile = field(repr=False)
    authz: AuthzService = field(repr=False)
    origin: str | None = None


def _local(owner: Owner) -> LocalOwner:
    if not isinstance(owner, LocalOwner):
        raise ValueError("a local credential needs a scoped session")
    return owner


def personal_definition(key: str) -> CredentialDefinition:
    definition = registry.get(key)
    if definition is None or "personal" not in definition.scopes:
        raise NotFoundError(
            "connection_definition_not_found", "개인 연결을 지원하는 서비스를 찾지 못했습니다."
        )
    return definition


def _fields(definition: CredentialDefinition) -> dict[str, FieldDef]:
    managed = {
        "refresh_token",
        "access_token",
        "expires_at",
        "authorization_code",
        "redirect_uri",
        "code_verifier",
    }
    return {
        prop.name: prop
        for prop in definition.properties
        if prop.kind != FieldKind.OAUTH_BUTTON
        and not (definition.pre_authentication is not None and prop.name in managed)
    }


def _validated_fields(definition: CredentialDefinition, params: dict[str, Any]) -> dict[str, Any]:
    fields = _fields(definition)
    if params.keys() - fields.keys():
        raise ValidationError("connection_fields_invalid", "지원하지 않는 입력값을 확인해 주세요.")
    values = {name: prop.default for name, prop in fields.items() if prop.default is not None}
    values.update(params)
    for name, prop in fields.items():
        show = prop.display_options.get("show", {})
        visible = all(values.get(key) in choices for key, choices in show.items())
        value = values.get(name)
        empty = value is None or isinstance(value, str) and not value.strip()
        if visible and prop.required and empty:
            raise ValidationError("connection_fields_missing", "필수 입력값을 확인해 주세요.")
        if empty:
            continue
        if prop.kind in {FieldKind.STRING, FieldKind.PASSWORD, FieldKind.MULTILINE}:
            valid = isinstance(value, str)
        elif prop.kind == FieldKind.SELECT:
            valid = any(option.get("value") == value for option in prop.options)
        elif prop.kind == FieldKind.TOGGLE:
            valid = isinstance(value, bool)
        elif prop.kind == FieldKind.NUMBER:
            valid = isinstance(value, int | float) and not isinstance(value, bool)
        else:
            valid = True
        if not valid:
            raise ValidationError("connection_fields_invalid", "입력값의 형식을 확인해 주세요.")
    return values


async def _owned_credential(local: LocalOwner, *, edit: bool = False) -> Credential:
    stored = (
        await credentials.get_for_user(local.db, local.profile.credential_id, local.context)
        if local.profile.credential_id
        else None
    )
    if stored is None or stored.definition_key != local.profile.definition_key:
        raise NotFoundError("connection_not_found", "내 연결을 찾지 못했습니다.")
    if edit:

        async def owned() -> Credential:
            return stored

        return await gate_row(
            local.authz, local.db, local.context, CREDENTIAL, stored.id, "can_edit", owned
        )
    return stored


class MoldyProvider(ConnectionProvider):
    key = "moldy"
    name = "몰디"
    kind: Kind = "vault"
    token_storage = "몰디가 암호화해 보관합니다."  # noqa: S105 — custody disclosure
    docs_url = ""
    capabilities: frozenset[Capability] = frozenset({"headers", "revoke"})
    definitions: Mapping[str, str] = {}

    async def start(
        self,
        owner: Owner,
        definition_key: str,
        *,
        state: str,
        scopes: tuple[str, ...],
        return_to: str,
    ) -> Start:
        local = _local(owner)
        definition = personal_definition(definition_key)
        if local.profile.credential_id is not None and definition.pre_authentication is not None:
            stored = await _owned_credential(local)
            result = await oauth_service.start_oauth(
                local.db,
                context=local.context,
                credential_id=stored.id,
                fallback_redirect_uri=return_to,
                return_to=local.origin,
                requested_scope=" ".join(scopes) or None,
                profile=local.profile,
                profile_state=state,
            )
            return Start(result.authorization_url)
        return Start(
            fields=tuple(
                CredentialFieldSchema(**prop.serialize()) for prop in _fields(definition).values()
            )
        )

    async def complete(
        self, owner: Owner, definition_key: str, *, state: str, params: dict[str, Any]
    ) -> Completed:
        local = _local(owner)
        definition = personal_definition(definition_key)
        values = _validated_fields(definition, params)
        if local.profile.credential_id is None:
            stored = await credentials.create(
                local.db,
                CredentialCreation(definition_key, local.profile.label, values),
                local.context,
            )
            if definition.pre_authentication is not None:
                stored.status = "auth_needed"
        else:
            stored = await _owned_credential(local, edit=True)
            if stored.status == "disabled":
                raise ConflictError("connection_disabled", "먼저 자격 증명을 켜 주세요.")
            await credentials.update(
                local.db,
                CredentialPatch(stored.id, local.context.user_id, data=values),
                local.context,
            )
        return Completed(credential_id=stored.id)

    async def status(self, profile: Profile) -> Status:
        local = _local(profile.owner)
        if local.profile.credential_id is None:
            return "pending"
        stored = await require_credential_use(
            local.db,
            credential_id=local.profile.credential_id,
            context=local.context,
            authz=local.authz,
        )
        if stored is None or stored.status == "disabled":
            return "revoked"
        return "active" if stored.status == "active" else "auth_needed"

    async def resolve(self, profile: Profile) -> HeaderAccount:
        from app.credentials.run_resolution import profile_headers

        local = _local(profile.owner)
        headers = await profile_headers(local.db, local.context, local.authz, local.profile.id)
        if not headers:
            raise Unsupported("headers")
        return HeaderAccount(headers)

    async def revoke(self, profile: Profile) -> bool:
        if profile.definition_key not in {"google_calendar_read_oauth2", "google_workspace_oauth2"}:
            raise Unsupported("revoke")
        stored = await _owned_credential(_local(profile.owner), edit=True)
        return await oauth_service.revoke_google_grant(stored)
