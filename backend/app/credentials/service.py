"""Credential persistence + audit-log service.

Handles encrypt/decrypt round trips, audit log emission, and the small set of
common queries used by the router. Kept separate from
``app/services/credential_service.py`` (legacy) which is scheduled for deletion
in M5.
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, date, datetime
from typing import Any, assert_never

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.candidates import candidate_predicate
from app.authz.connection_scope import sync_local_status
from app.authz.denials import permission_required
from app.authz.org_context import OrgContext
from app.authz.platform_scope import PlatformScope
from app.authz.private_actor import (
    PrivateResourceActor,
    require_private_actor,
    resolve_private_actor,
)
from app.authz.scoping import private_scoped
from app.credentials import tenant_encryption
from app.credentials.allowed_hosts import default_allowed_hosts
from app.credentials.creation import CredentialCreation
from app.credentials.external_secrets import resolve_external_refs
from app.credentials.mutation_scope import (
    CredentialAuditQuery,
    CredentialPatch,
    CredentialScope,
    CredentialTestRecord,
    accept_credential_version,
    load_scoped_credential,
    manages_for_owner,
    require_actor,
)
from app.credentials.registry import registry
from app.error_codes import credential_secrets_required
from app.marketplace.redaction import without_url_queries
from app.models.credential import Credential
from app.models.credential_audit_log import CredentialAuditLog
from app.security import cipher
from app.security.key_provider import get_active_key, get_keys
from app.security.tenant_keys import TenantDataKey
from app.services import audit_service

logger = logging.getLogger(__name__)

OAUTH_DEFINITIONS = {"google_workspace_oauth2", "mcp_oauth2", "google_calendar_read_oauth2"}


def _require_calendar_client(data: dict[str, Any], shared: bool) -> None:
    from app.exceptions import AppError

    if (
        shared
        or set(data) != {"client_id", "client_secret"}
        or not all(isinstance(v, str) and v.strip() for v in data.values())
    ):
        raise AppError(
            "invalid_calendar_client",
            "개인 캘린더의 클라이언트 정보를 확인하고 동의 창에서 연결해 주세요.",
            422,
        )


OAUTH_PRESERVED_FIELDS = {
    "auth_url",
    "access_token_url",
    "registration_url",
    "client_id",
    "client_secret",
    "grant_type",
    "authentication",
    "scope",
    "access_token",
    "refresh_token",
    "expires_at",
    "token_type",
    "id_token",
    "account_identifier",
    "oauth_connected_at",
}
OAUTH_IDENTITY_FIELDS = {
    "server_url",
    "auth_url",
    "authorization_url",
    "access_token_url",
    "token_url",
    "registration_url",
    "authorization_server_url",
    "client_id",
}


def _oauth_identity_changed(existing: dict[str, Any], payload: dict[str, Any]) -> bool:
    for key in OAUTH_IDENTITY_FIELDS:
        if key not in payload:
            continue
        old = existing.get(key)
        new = payload.get(key)
        if old != new and (old not in (None, "") or new not in (None, "")):
            return True
    return False


def encrypt_data(data: dict[str, Any]) -> tuple[str, str, list[str]]:
    """Serialize and encrypt ``data``. Returns ``(blob, key_id, field_keys)``."""

    active = get_active_key()
    blob = cipher.encrypt(json.dumps(data, ensure_ascii=False), active)
    return blob, active.key_id, sorted(data.keys())


def decrypt_data(blob: str) -> dict[str, Any]:
    """Decrypt an instance-key (0x01) ``blob`` to a dict; 0x02 needs its row."""

    tenant_encryption.require_row_context(blob)
    plaintext = cipher.decrypt(blob, get_keys())
    parsed = json.loads(plaintext)
    if not isinstance(parsed, dict):
        raise ValueError("decrypted credential payload is not an object")
    return parsed


async def decrypt_with_external(source: Credential | str) -> dict[str, Any]:
    """Decrypt and resolve any ``__external__`` references in the payload.

    Pass the ``Credential`` row so company-key (0x02) ciphertext can be bound
    to its company/table/row AAD; a bare blob only decrypts format 0x01.
    """

    if isinstance(source, Credential):
        raw = await tenant_encryption.open_payload(source)
    else:
        raw = decrypt_data(source)
    return await resolve_external_refs(raw)


async def list_for_user(db: AsyncSession, context: OrgContext) -> list[Credential]:
    """Return user-facing credentials only — system rows are hidden.

    Pickers (model Health, agent settings, MCP wizard) call this so a
    misclick doesn't bind an operator key to a user agent.
    """

    await require_private_actor(db, context)
    result = await db.execute(
        private_scoped(select(Credential), Credential, context)
        .where(Credential.is_system.is_(False))
        .order_by(Credential.created_at.desc())
    )
    return list(result.scalars().all())


async def list_candidates(db: AsyncSession, context: OrgContext) -> list[Credential]:
    """Enforced list page: own and granted non-system rows, confirmed by BatchCheck (8.10)."""

    await require_private_actor(db, context)
    result = await db.execute(
        select(Credential)
        .where(candidate_predicate(Credential, "credential", context))
        .order_by(Credential.created_at.desc())
    )
    return list(result.scalars().all())


async def get_for_user(
    db: AsyncSession, credential_id: uuid.UUID, context: OrgContext, *, fresh: bool = False
) -> Credential | None:
    """Look up a user-facing credential. System rows return None here so
    user-facing endpoints can't accidentally read them."""

    await require_private_actor(db, context)
    result = await db.execute(
        private_scoped(select(Credential), Credential, context)
        .where(
            Credential.id == credential_id,
            Credential.is_system.is_(False),
        )
        .execution_options(populate_existing=fresh)
    )
    return result.scalar_one_or_none()


async def list_system(db: AsyncSession) -> list[Credential]:
    """Platform credentials only: company shared ones are ``is_system`` too (E-07)."""

    result = await db.execute(
        select(Credential)
        .where(Credential.is_system.is_(True), Credential.tenant_id.is_(None))
        .order_by(Credential.created_at.desc())
    )
    return list(result.scalars().all())


async def get_system(db: AsyncSession, credential_id: uuid.UUID) -> Credential | None:
    """Look up a system credential by id (no user filter)."""

    result = await db.execute(
        select(Credential).where(
            Credential.id == credential_id,
            Credential.is_system.is_(True),
            Credential.tenant_id.is_(None),
        )
    )
    return result.scalar_one_or_none()


async def find_system_by_definition(db: AsyncSession, definition_key: str) -> Credential | None:
    """First active system credential matching ``definition_key`` (e.g.
    ``anthropic``). Powers the assistant agent's tiered ENV → system
    credential fallback."""

    result = await db.execute(
        select(Credential)
        .where(
            Credential.is_system.is_(True),
            Credential.tenant_id.is_(None),
            Credential.definition_key == definition_key,
            Credential.status == "active",
        )
        .order_by(Credential.created_at.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


LLM_DEFINITION_TO_ENV_KEY: dict[str, str] = {
    "anthropic": "anthropic",
    "openai": "openai",
    "google_genai": "google",
    "openrouter": "openrouter",
}

PROVIDER_TO_DEFINITION_KEY: dict[str, str] = {
    "anthropic": "anthropic",
    "openai": "openai",
    "google": "google_genai",
    "openrouter": "openrouter",
    "openai_compatible": "openai_compatible",
}


def key_expiry(definition_key: str, expires_on: date | None) -> date | None:
    if expires_on is not None and definition_key in OAUTH_DEFINITIONS:
        from app.exceptions import ValidationError

        raise ValidationError(
            "validation_error", "자동 갱신되는 OAuth 연결에는 만료일을 설정할 수 없어요."
        )
    return expires_on


async def write_audit_log(
    db: AsyncSession,
    *,
    credential_id: uuid.UUID,
    actor_user_id: uuid.UUID | None,
    action: str,
    source: str = "api",
    ip: str | None = None,
    user_agent: str | None = None,
    error: str | None = None,
    metadata: dict[str, Any] | None = None,
    execution_conversation_id: str | None = None,
) -> CredentialAuditLog:
    error = without_url_queries(error) if error else error
    event = await audit_service.record_event(
        db,
        actor_type="user" if actor_user_id is not None else source,
        actor_user_id=actor_user_id,
        owner_user_id=actor_user_id,
        action=f"credential.{action}",
        target_type="credential",
        target_id=credential_id,
        outcome="failure" if error else "success",
        reason_code=action if error else None,
        reason_message=error,
        ip_address=ip,
        user_agent_value=user_agent,
        metadata={"source": source, **(metadata or {})},
        execution_conversation_id=execution_conversation_id,
    )
    if event.target_type == audit_service.ROOM_EXECUTION_TARGET:
        source = audit_service.ROOM_EXECUTION_TARGET
    log = CredentialAuditLog(
        credential_id=credential_id,
        actor_user_id=actor_user_id,
        action=action,
        source=source,
        ip=ip,
        user_agent=user_agent,
        error=error,
        log_metadata=metadata,
    )
    db.add(log)
    return log


async def create(
    db: AsyncSession,
    creation: CredentialCreation,
    context: OrgContext | PlatformScope,
    *,
    operator_id: uuid.UUID | None = None,
) -> Credential:
    """Persist personal scope or an explicitly requested platform credential."""
    match context:
        case OrgContext():
            await resolve_private_actor(
                db, PrivateResourceActor(context.user_id, context.org_id, context.tenant_id)
            )
            user_id, org_id, tenant_id = context.user_id, context.org_id, context.tenant_id
            scope, is_system = "personal", False
        case PlatformScope():
            user_id, org_id, tenant_id = None, None, None
            scope, is_system = "platform", True
        case unreachable:
            assert_never(unreachable)

    from app.exceptions import AppError

    definition = registry.get(creation.definition_key)
    if definition and scope not in definition.scopes:
        raise AppError(
            code="invalid_scope", message="회사 검색 설정에서만 등록할 수 있습니다.", status=422
        )
    cred = Credential(
        id=uuid.uuid4(),
        user_id=user_id,
        org_id=org_id,
        tenant_id=tenant_id,
        scope=scope,
        definition_key=creation.definition_key,
        expires_on=key_expiry(creation.definition_key, creation.expires_on),
        allowed_hosts=default_allowed_hosts(creation.definition_key),
        name=creation.name,
        is_shared=creation.is_shared,
        is_system=is_system,
        status="active",
    )
    if creation.definition_key == "google_calendar_read_oauth2":
        _require_calendar_client(dict(creation.data), creation.is_shared)
        cred.status = "auth_needed"
    await tenant_encryption.seal(cred, dict(creation.data), db=db)
    db.add(cred)
    await db.flush()
    await write_audit_log(
        db,
        credential_id=cred.id,
        actor_user_id=user_id or operator_id,
        action="create",
        source=creation.source,
        metadata={
            "definition_key": creation.definition_key,
            "expires_on": cred.expires_on.isoformat() if cred.expires_on else None,
        },
    )
    if cred.expires_on is not None:
        from app.credentials.expiry_notices import remind_if_due

        await remind_if_due(db, cred)
    return cred


async def _require_manager_patch(
    db: AsyncSession, credential: Credential, patch: CredentialPatch
) -> None:
    """Someone who manages another member's credential cannot share it, and replaces every
    stored secret with its values: one that stayed would be sent to the address they set."""
    if patch.is_shared not in (None, credential.is_shared):
        raise permission_required("can_share", request_access=False)
    if patch.data is None:
        return
    definition = registry.get(credential.definition_key)
    plain = definition.plain_fields() if definition else set()
    stored = await tenant_encryption.open_payload(credential, db=db)
    kept = {name for name, value in stored.items() if value} - plain - patch.data.keys()
    if kept:
        raise credential_secrets_required(sorted(kept))


async def update(
    db: AsyncSession,
    patch: CredentialPatch,
    context: CredentialScope,
    *,
    if_match: str | None = None,
) -> Credential:
    require_actor(context, patch.actor_user_id)
    credential = await load_scoped_credential(db, patch.credential_id, context)
    if if_match is not None:
        accept_credential_version(credential, if_match)
    if manages_for_owner(credential, context):
        await _require_manager_patch(db, credential, patch)
    metadata: dict[str, Any] = {}
    calendar = credential.definition_key == "google_calendar_read_oauth2"
    if calendar and patch.is_shared:
        from app.exceptions import AppError

        raise AppError("personal_only", "개인 캘린더 연결은 공유할 수 없어요.", 422)
    if patch.name is not None and patch.name != credential.name:
        credential.name = patch.name
        metadata["name_changed"] = True
    if patch.data is not None:
        payload = dict(patch.data)
        if calendar:
            _require_calendar_client(payload, False)
        elif credential.definition_key in OAUTH_DEFINITIONS:
            existing = await tenant_encryption.open_payload(credential, db=db)
            if not _oauth_identity_changed(existing, payload):
                for key in OAUTH_PRESERVED_FIELDS:
                    if key in existing and key not in payload:
                        payload[key] = existing[key]
        elif patch.merge_data:
            payload = {**await tenant_encryption.open_payload(credential, db=db), **payload}
        await tenant_encryption.seal(credential, payload, db=db)
        metadata["data_changed"] = True
    if patch.is_shared is not None:
        credential.is_shared = patch.is_shared
        metadata["is_shared"] = patch.is_shared
    if patch.expires_on != "unchanged":
        metadata["expires_on_before"] = (
            credential.expires_on.isoformat() if credential.expires_on else None
        )
        credential.expires_on = key_expiry(credential.definition_key, patch.expires_on)
        metadata["expires_on"] = patch.expires_on.isoformat() if patch.expires_on else None
    if patch.status is not None:
        credential.status = patch.status
        metadata["status"] = patch.status
    if (
        calendar
        and (patch.data is not None or patch.status == "active")
        and credential.status != "disabled"
    ):
        credential.status = "auth_needed"
        metadata["status"] = credential.status
    if metadata or if_match is not None:
        await write_audit_log(
            db,
            credential_id=credential.id,
            actor_user_id=patch.actor_user_id,
            action="update",
            source=patch.source,
            metadata=metadata,
        )
    await db.flush([credential])
    if "status" in metadata:
        await sync_local_status(db, credential)
    if credential.expires_on is not None:
        from app.credentials.expiry_notices import remind_if_due

        await remind_if_due(db, credential)
    return credential


async def record_test(
    db: AsyncSession, record: CredentialTestRecord, context: CredentialScope
) -> None:
    require_actor(context, record.actor_user_id)
    credential = await load_scoped_credential(db, record.credential_id, context)
    result = dict(record.result)
    message = result.get("message")
    credential.last_tested_at = datetime.now(UTC).replace(tzinfo=None)
    credential.last_test_result = result
    await write_audit_log(
        db,
        credential_id=credential.id,
        actor_user_id=record.actor_user_id,
        action="test",
        source=record.source,
        metadata={"success": bool(result.get("success"))},
        error=message if not result.get("success") and isinstance(message, str) else None,
    )
    await db.flush([credential])


async def re_encrypt_with_active_key(
    db: AsyncSession,
    credential: Credential,
    *,
    actor_user_id: uuid.UUID | None = None,
    source: str = "rotation",
    key: TenantDataKey | None = None,
) -> Credential:
    """Re-encrypt ``credential.data_encrypted`` with the active key.

    The blob is decrypted with whichever key it was originally written under
    (instance keys for 0x01, the company key named in a 0x02 blob), then
    re-encrypted with the current active key — the company's active data key
    for company-scoped rows when ``TENANT_DATA_KEYS_ENABLED`` is on, else the
    active instance key. ``key_id`` is updated and a ``rotate`` audit log is
    written. ``key`` pins a specific company key (company key rotation).
    Caller commits.
    """

    previous_blob = credential.data_encrypted
    plaintext = await tenant_encryption.open_payload(credential, db=db)
    await tenant_encryption.seal(credential, plaintext, db=db, key=key)
    new_key_id = credential.key_id
    if credential.data_encrypted == previous_blob:
        return credential
    await write_audit_log(
        db,
        credential_id=credential.id,
        actor_user_id=actor_user_id,
        action="rotate",
        source=source,
        metadata={"key_id": new_key_id},
    )
    return credential


async def list_audit_logs(
    db: AsyncSession, target: CredentialAuditQuery, context: CredentialScope
) -> list[CredentialAuditLog]:
    await load_scoped_credential(db, target.credential_id, context)
    result = await db.execute(
        select(CredentialAuditLog)
        .where(
            CredentialAuditLog.credential_id == target.credential_id,
            CredentialAuditLog.source != audit_service.ROOM_EXECUTION_TARGET,
        )
        .order_by(CredentialAuditLog.created_at.desc())
        .limit(target.limit)
    )
    return list(result.scalars().all())


__all__ = [
    "LLM_DEFINITION_TO_ENV_KEY",
    "PROVIDER_TO_DEFINITION_KEY",
    "create",
    "decrypt_data",
    "decrypt_with_external",
    "encrypt_data",
    "find_system_by_definition",
    "get_for_user",
    "get_system",
    "key_expiry",
    "list_audit_logs",
    "list_for_user",
    "list_system",
    "re_encrypt_with_active_key",
    "record_test",
    "update",
    "write_audit_log",
]
