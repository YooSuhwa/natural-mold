"""Authenticated starts and form completion. OAuth callbacks only trust stored state."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import Request, Response
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz import audit_actions
from app.authz.connection_scope import my_profile_state
from app.authz.error_codes import authorization_error
from app.authz.org_context import OrgContext
from app.authz.resource_lifecycle import LifecycleChange, apply_lifecycle, on_resource_created
from app.authz.service import AuthzService
from app.config import settings
from app.credentials.oauth_browser import remember_browser
from app.credentials.oauth_service import (
    OAUTH_STATE_TTL_SECONDS,
    gc_oauth_states,
    hash_oauth_state,
    utcnow_naive,
)
from app.exceptions import ConflictError, ExternalServiceError, ValidationError
from app.models.connection_profile import ConnectionProfile
from app.models.credential import Credential
from app.models.credential_oauth_state import CredentialOAuthState
from app.schemas.connection import (
    BeginConnection,
    ConnectionActive,
    ConnectionData,
    ConnectionForm,
    ConnectionRedirect,
    ConnectionResource,
    Reconnect,
)
from app.services import credential_binding_service as bindings
from app.services.tool_connection_waits import request_checks_after_change

from .contracts import Completed
from .profiles import ensure_label, lock_current_profile, lock_owner, set_initial_default
from .providers.moldy import personal_definition
from .service import checked, provider_profile, record, require_provider
from .versioning import IfMatch, binding_version, selection_changed


@dataclass(frozen=True, slots=True)
class Flow:
    db: AsyncSession
    ctx: OrgContext
    authz: AuthzService
    request: Request
    response: Response
    match: IfMatch

    @property
    def origin(self) -> str | None:
        origin = self.request.headers.get("origin")
        if origin and (
            origin in settings.cors_origins_list or origin == str(self.request.base_url).rstrip("/")
        ):
            return origin
        return None


def _metadata(
    row: ConnectionProfile, scopes: tuple[str, ...], resource: ConnectionResource | None
) -> dict[str, Any]:
    return {
        "tenant_id": str(row.tenant_id),
        "org_id": str(row.org_id),
        "provider_key": row.provider_key,
        "definition_key": row.definition_key,
        "profile_revision": row.revision,
        "scopes": list(scopes),
        "resource": resource.model_dump(mode="json") if resource else None,
    }


async def _start(
    flow: Flow,
    row: ConnectionProfile,
    scopes: tuple[str, ...],
    resource: ConnectionResource | None = None,
) -> ConnectionForm | ConnectionRedirect:
    db, ctx = flow.db, flow.ctx
    provider = await require_provider(db, ctx.tenant_id, row.provider_key)
    local = provider.key == "moldy"
    if not local and row.definition_key not in provider.definitions:
        raise ValidationError(
            "connection_unknown_app", "이 공급자가 지원하는 서비스를 선택해 주세요."
        )
    owner = provider_profile(db, ctx, row, authz=flow.authz, origin=flow.origin).owner
    state = secrets.token_urlsafe(32)
    callback = str(
        flow.request.url_for("oauth2_callback" if local else "connection_oauth_callback")
    )
    started = await checked(
        provider.start(owner, row.definition_key, state=state, scopes=scopes, return_to=callback)
    )
    url = started.authorization_url
    if url:
        target = urlsplit(url)
        if (
            target.scheme != "https"
            or not target.hostname
            or target.username is not None
            or target.password is not None
        ):
            raise ExternalServiceError(
                "connection_redirect_invalid", "로그인 주소를 확인하지 못했습니다."
            )
    target_version = (
        await binding_version(db, ctx, target=(resource.type, resource.id)) if resource else None
    )
    if not local or not url:
        now = utcnow_naive()
        await gc_oauth_states(db, now=now)
        db.add(
            CredentialOAuthState(
                state_hash=hash_oauth_state(state),
                profile_id=row.id,
                user_id=ctx.user_id,
                origin="connection" if url else "connection_form",
                redirect_uri=callback,
                return_to=flow.origin,
                expires_at=now + timedelta(seconds=OAUTH_STATE_TTL_SECONDS),
                metadata_json={
                    **_metadata(row, scopes, resource),
                    "binding_version": target_version,
                },
            )
        )
    elif resource:
        pending = await db.scalar(
            select(CredentialOAuthState).where(
                CredentialOAuthState.state_hash == hash_oauth_state(state),
                my_profile_state(ctx, row.id),
            )
        )
        if pending is None:
            raise ConflictError("connection_changed", "연결 정보를 다시 확인해 주세요.")
        pending.metadata_json = {
            **(pending.metadata_json or {}),
            "resource": resource.model_dump(mode="json"),
            "binding_version": target_version,
        }
    await record(
        db,
        ctx,
        row.id,
        audit_actions.CONNECTION_START,
        {"provider_key": row.provider_key, "definition_key": row.definition_key},
    )
    if url:
        remember_browser(flow.response, callback, state)
        return ConnectionRedirect(connection_id=row.id, authorization_url=url, state=state)
    return ConnectionForm(connection_id=row.id, fields=list(started.fields))


async def begin(flow: Flow, payload: BeginConnection) -> ConnectionForm | ConnectionRedirect:
    db, ctx = flow.db, flow.ctx
    await require_provider(db, ctx.tenant_id, payload.provider_key)
    if payload.resource:
        resource = payload.resource
        target = await bindings.load_target(db, ctx, flow.authz, resource.type, resource.id)
        if (
            payload.provider_key != "moldy"
            or target.credential_mode != "per_user"
            or payload.definition_key not in bindings.accepted_types(target)
        ):
            raise ValidationError(
                "connection_target_mismatch", "이 도구와 연결할 수 있는 서비스를 선택해 주세요."
            )
    await lock_owner(db, ctx)
    await flow.match.require(db, ctx)
    await ensure_label(db, ctx, payload.provider_key, payload.definition_key, payload.label)
    row = ConnectionProfile(
        user_id=ctx.user_id,
        org_id=ctx.org_id,
        tenant_id=ctx.tenant_id,
        provider_key=payload.provider_key,
        definition_key=payload.definition_key,
        label=payload.label,
        status="pending",
    )
    db.add(row)
    await db.flush()
    return await _start(flow, row, tuple(payload.scopes), payload.resource)


async def reconnect(
    flow: Flow, profile_id: UUID, payload: Reconnect
) -> ConnectionForm | ConnectionRedirect:
    row = await lock_current_profile(flow.db, flow.ctx, profile_id, flow.match)
    row.revision += 1
    return await _start(flow, row, tuple(payload.scopes))


async def activate_external(
    db: AsyncSession, ctx: OrgContext, row: ConnectionProfile, used: Completed
) -> None:
    if (
        not used.external_account_ref
        or len(used.external_account_ref) > 200
        or used.credential_id is not None
    ):
        raise ExternalServiceError(
            "connection_account_missing", "서비스에서 연결한 계정을 확인하지 못했습니다."
        )
    await set_initial_default(db, ctx, row)
    if row.external_account_ref is not None:
        row.credential_revision += 1
    row.external_account_ref = used.external_account_ref
    row.account_hint = used.account_hint[:200] if used.account_hint else None
    row.status = "active"
    row.revision += 1


async def record_activation(db: AsyncSession, ctx: OrgContext, row: ConnectionProfile) -> None:
    await record(
        db,
        ctx,
        row.id,
        audit_actions.CONNECTION_COMPLETE,
        {"provider_key": row.provider_key, "definition_key": row.definition_key},
    )


async def complete_form(
    flow: Flow, profile_id: UUID, payload: ConnectionData
) -> ConnectionActive | ConnectionRedirect:
    db, ctx = flow.db, flow.ctx
    row = await lock_current_profile(db, ctx, profile_id, flow.match)
    provider = await require_provider(db, ctx.tenant_id, row.provider_key)
    now = utcnow_naive()
    pending = await db.scalar(
        select(CredentialOAuthState)
        .where(
            CredentialOAuthState.origin == "connection_form",
            my_profile_state(ctx, row.id),
            CredentialOAuthState.expires_at > now,
            CredentialOAuthState.consumed_at.is_(None),
        )
        .order_by(CredentialOAuthState.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if pending is None or (pending.metadata_json or {}).get("profile_revision") != row.revision:
        raise ConflictError(
            "connection_form_expired", "연결 양식이 만료됐습니다. 다시 연결해 주세요."
        )
    metadata = pending.metadata_json or {}
    resource = (
        ConnectionResource.model_validate(metadata["resource"])
        if metadata.get("resource")
        else None
    )
    saved = metadata.get("binding_version")
    if await selection_changed(db, ctx, resource, saved):
        raise authorization_error("stale_version")
    pending.consumed_at = now
    owner = provider_profile(db, ctx, row, authz=flow.authz).owner
    used = await checked(
        provider.complete(owner, row.definition_key, state="", params=dict(payload.data))
    )
    lifecycle = LifecycleChange()
    response: ConnectionRedirect | ConnectionActive = ConnectionActive(connection_id=row.id)
    if row.provider_key == "moldy":
        if used.credential_id is None:
            raise ConflictError("connection_changed", "자격 증명을 다시 확인해 주세요.")
        credential = await db.get_one(Credential, used.credential_id)
        if row.credential_id is None:
            lifecycle = await on_resource_created(db, credential, mode=flow.authz.mode)
        row.credential_id = credential.id
        row.revision += 1
        if personal_definition(row.definition_key).pre_authentication is not None:
            row.status = "auth_needed"
            await db.flush()
            redirect = await _start(flow, row, tuple(metadata["scopes"]), resource)
            if not isinstance(redirect, ConnectionRedirect):
                raise ConflictError("connection_redirect_missing", "로그인을 다시 시작해 주세요.")
            response = redirect
        else:
            row.status = "active"
    else:
        await activate_external(db, ctx, row, used)
    if isinstance(response, ConnectionActive):
        await record_activation(db, ctx, row)
    await db.commit()
    await apply_lifecycle(lifecycle, flow.authz)
    if isinstance(response, ConnectionActive) and used.credential_id:
        if resource:
            await lock_owner(db, ctx)
            if await selection_changed(db, ctx, resource, saved):
                raise authorization_error("stale_version")
            await bindings.bind(
                db,
                ctx,
                flow.authz,
                resource_type=resource.type,
                resource_id=resource.id,
                profile_id=profile_id,
                request=flow.request,
            )
            await db.commit()
        await request_checks_after_change(
            db,
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            user_id=ctx.user_id,
            credential_id=used.credential_id,
        )
    return response
