"""Credential API — greenfield rewrite.

Endpoints:
- ``GET    /api/credential-types``                  catalog of definitions
- ``GET    /api/credentials``                       list user's credentials
- ``POST   /api/credentials``                       create
- ``GET    /api/credentials/{id}``                  detail (no decrypted data)
- ``PATCH  /api/credentials/{id}``                  update
- ``DELETE /api/credentials/{id}``                  delete
- ``POST   /api/credentials/{id}/test``             run test recipe on stored data
- ``POST   /api/credentials/preview-test``          run test on raw form data
- ``GET    /api/credentials/{id}/audit-logs``       recent audit log entries
- OAuth2 routes live in ``credential_oauth`` and are mounted here.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.model_factory import clear_model_cache
from app.authz.credential_binding_scope import drop_bindings_for
from app.authz.credential_usage import require_credential_unused
from app.authz.org_context import OrgContext
from app.authz.platform_scope import PlatformScope
from app.authz.policies import CANDIDATES, CATALOG, RES, SELF, SUPER, authz_policy
from app.authz.resource_gate import CREDENTIAL, gate_list, gate_row
from app.authz.resource_lifecycle import apply_lifecycle, on_resource_created, on_resource_deleted
from app.authz.runtime import get_authz
from app.authz.service import AuthzService
from app.credentials import service as credential_service
from app.credentials.boundary import open_values
from app.credentials.company_use import usable_company_credentials
from app.credentials.creation import CredentialCreation
from app.credentials.mutation_scope import (
    CredentialAuditQuery,
    CredentialEditScope,
    CredentialPatch,
    CredentialScope,
    CredentialTestRecord,
    load_scoped_credential,
)
from app.credentials.registry import registry
from app.credentials.tester import CredentialTester
from app.dependencies import (
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    require_platform_operator,
    verify_csrf,
)
from app.error_codes import (
    credential_not_found,
    system_credential_not_found,
    unknown_credential_definition,
)
from app.exceptions import AppError
from app.llm_gateway.registry import require_unused
from app.models.credential import Credential
from app.routers import credential_oauth
from app.schemas.credential import (
    CompanySharedCredentialResponse,
    CredentialAuditLogResponse,
    CredentialCreate,
    CredentialDefinitionSchema,
    CredentialResponse,
    CredentialTestResponse,
    CredentialUpdate,
    PreviewTestRequest,
)
from app.schemas.model import DiscoveredModelSchema
from app.services import model_discovery
from app.services.credential_binding_service import describe_credential_conflict
from app.services.tenants.versioning import etag
from app.services.tool_connection_waits import request_checks_after_change

router = APIRouter(tags=["credentials"])

system_router = APIRouter(prefix="/api/system-credentials", tags=["credentials"])

catalog_router = APIRouter(prefix="/api/credential-types", tags=["credentials"])
crud_router = APIRouter(prefix="/api/credentials", tags=["credentials"])


def _reads_raw_text(cred: Credential, viewer_id: uuid.UUID | None) -> bool:
    """What a call sent, got back or failed with can hold a secret or another
    person's query: only the owner, or a system row's operator, reads it."""
    return cred.is_system or cred.user_id == viewer_id


def _visible_test(
    cred: Credential, result: dict[str, Any], viewer_id: uuid.UUID | None
) -> dict[str, Any]:
    if _reads_raw_text(cred, viewer_id):
        return result
    return {key: value for key, value in result.items() if key != "details"}


def _to_response(cred: Credential, viewer_id: uuid.UUID | None = None) -> CredentialResponse:
    return CredentialResponse(
        id=cred.id,
        user_id=cred.user_id,
        definition_key=cred.definition_key,
        name=cred.name,
        field_keys=cred.field_keys or [],
        is_shared=cred.is_shared,
        is_system=cred.is_system,
        status=cred.status,
        expires_on=cred.expires_on,
        key_id=cred.key_id,
        last_used_at=cred.last_used_at,
        last_tested_at=cred.last_tested_at,
        last_test_result=cred.last_test_result
        and _visible_test(cred, cred.last_test_result, viewer_id),
        created_at=cred.created_at,
        updated_at=cred.updated_at,
    )


def _request_meta(request: Request) -> tuple[str | None, str | None]:
    client = request.client.host if request.client else None
    return client, request.headers.get("user-agent")


async def _load_owned(
    db: AsyncSession,
    credential_id: uuid.UUID,
    context: OrgContext,
    authz: AuthzService,
    permission: str = "can_use",
) -> Credential:
    """Owner lookup is the legacy answer; ``credential#permission`` decides when enforced."""

    async def legacy() -> Credential:
        cred = await credential_service.get_for_user(db, credential_id, context)
        if cred is None:
            raise credential_not_found()
        return cred

    return await gate_row(authz, db, context, CREDENTIAL, credential_id, permission, legacy)


async def _load_editable(
    db: AsyncSession, credential_id: uuid.UUID, context: OrgContext, authz: AuthzService
) -> tuple[Credential, CredentialScope]:
    """The row and the scope its services need: enforced, ``can_edit`` also admits a manager."""
    cred = await _load_owned(db, credential_id, context, authz, "can_edit")
    enforced = authz.enforces(CREDENTIAL.fga_type)
    return cred, CredentialEditScope(cred.id, context) if enforced else context


async def _request_checks(db: AsyncSession, context: OrgContext, credential_id: uuid.UUID) -> None:
    """D6: the saved key may resolve the caller's waits and those naming this credential.
    The response is built before, as a failed check request rolls the session back."""
    await request_checks_after_change(
        db,
        tenant_id=context.tenant_id,
        credential_id=credential_id,
        user_id=context.user_id,
        org_id=context.org_id,
    )


def _invalidate_model_clients(definition_key: str) -> None:
    if definition_key in credential_service.PROVIDER_TO_DEFINITION_KEY.values():
        clear_model_cache()


@catalog_router.get("", response_model=list[CredentialDefinitionSchema])
@authz_policy(CATALOG)
async def list_credential_types() -> list[CredentialDefinitionSchema]:
    return [CredentialDefinitionSchema(**d.serialize()) for d in registry.all()]


@catalog_router.get("/{key}", response_model=CredentialDefinitionSchema)
@authz_policy(CATALOG)
async def get_credential_type(key: str) -> CredentialDefinitionSchema:
    definition = registry.get(key)
    if definition is None:
        raise unknown_credential_definition(key)
    return CredentialDefinitionSchema(**definition.serialize())


@crud_router.get("", response_model=list[CredentialResponse])
@authz_policy(CANDIDATES("credential", "can_use"))
async def list_credentials(
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[CredentialResponse]:
    creds = await credential_service.list_for_user(db, context)
    creds = await gate_list(
        authz,
        context,
        "credential",
        "can_use",
        creds,
        lambda cred: cred.id,
        candidates=lambda: credential_service.list_candidates(db, context),
    )
    return [_to_response(c, context.user_id) for c in creds]


@crud_router.get("/company-shared", response_model=list[CompanySharedCredentialResponse])
@authz_policy(SELF)
async def list_company_shared_credentials(
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
) -> list[CompanySharedCredentialResponse]:
    """Company shared credentials designated to the caller's organization (plan P2-3)."""
    rows = await usable_company_credentials(
        db, user_id=context.user_id, org_id=context.org_id, tenant_id=context.tenant_id
    )
    return [
        CompanySharedCredentialResponse(
            id=row.id,
            name=row.name,
            definition_key=row.definition_key,
            status=row.status,
        )
        for row in rows
    ]


@crud_router.post("", response_model=CredentialResponse, status_code=201)
@authz_policy(SELF)
async def create_credential(
    payload: CredentialCreate,
    reply: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> CredentialResponse:
    if registry.get(payload.definition_key) is None:
        raise HTTPException(
            status_code=400,
            detail=f"unknown definition '{payload.definition_key}'",
        )
    name = payload.normalized_name()
    cred = await credential_service.create(
        db,
        CredentialCreation(
            definition_key=payload.definition_key,
            name=name,
            data=payload.data,
            expires_on=payload.expires_on,
            is_shared=payload.is_shared,
        ),
        context,
    )
    change = await on_resource_created(db, cred, mode=authz.mode)
    await db.commit()
    await db.refresh(cred)
    reply.headers["ETag"] = etag(cred.updated_at)
    await apply_lifecycle(change, authz)
    _invalidate_model_clients(payload.definition_key)
    response = _to_response(cred, context.user_id)
    await _request_checks(db, context, cred.id)
    return response


@crud_router.get("/{credential_id}", response_model=CredentialResponse)
@authz_policy(RES("credential", "can_use", param="credential_id", min_visible="can_use"))
async def get_credential(
    credential_id: uuid.UUID,
    reply: Response,
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> CredentialResponse:
    cred = await _load_owned(db, credential_id, context, authz)
    reply.headers["ETag"] = etag(cred.updated_at)
    return _to_response(cred, context.user_id)


@crud_router.patch("/{credential_id}", response_model=CredentialResponse)
@authz_policy(RES("credential", "can_edit", param="credential_id", min_visible="can_use"))
async def update_credential(
    credential_id: uuid.UUID,
    payload: CredentialUpdate,
    reply: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    if_match: str = Header("", alias="If-Match"),
    authz: AuthzService = Depends(get_authz),
) -> CredentialResponse:
    cred, scope = await _load_editable(db, credential_id, context, authz)
    if payload.name is not None:
        from app.schemas.markers import check_reserved_marker

        check_reserved_marker(payload.name, "name")
    await credential_service.update(
        db,
        CredentialPatch(
            credential_id=cred.id,
            actor_user_id=user.id,
            name=payload.name,
            data=payload.data,
            merge_data=payload.merge_data,
            is_shared=payload.is_shared,
            status=payload.status,
            expires_on=payload.expires_on
            if "expires_on" in payload.model_fields_set
            else "unchanged",
        ),
        scope,
        if_match=if_match,
    )
    await db.commit()
    await db.refresh(cred)
    reply.headers["ETag"] = etag(cred.updated_at)
    _invalidate_model_clients(cred.definition_key)
    response = _to_response(cred, context.user_id)
    await _request_checks(db, context, cred.id)
    return response


@crud_router.delete("/{credential_id}", status_code=204)
@authz_policy(RES("credential", "can_delete", param="credential_id", min_visible="can_use"))
async def delete_credential(
    credential_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> None:
    cred = await _load_owned(db, credential_id, context, authz, "can_delete")
    await require_unused(db, cred)
    async with describe_credential_conflict(db, context, authz):
        await require_credential_unused(db, cred, authz, viewer_id=user.id)
    definition_key = cred.definition_key
    await credential_service.write_audit_log(
        db,
        credential_id=cred.id,
        actor_user_id=user.id,
        action="delete",
    )
    change = await on_resource_deleted(db, cred, mode=authz.mode)
    await db.delete(cred)
    await db.commit()
    await apply_lifecycle(change, authz)
    _invalidate_model_clients(definition_key)


async def _load_system(db: AsyncSession, credential_id: uuid.UUID) -> Credential:
    cred = await credential_service.get_system(db, credential_id)
    if cred is None:
        raise system_credential_not_found()
    return cred


@system_router.get("", response_model=list[CredentialResponse])
@authz_policy(SUPER)
async def list_system_credentials(
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_platform_operator),
) -> list[CredentialResponse]:
    """List all operator-managed system credentials. Super_user only."""

    creds = await credential_service.list_system(db)
    return [_to_response(c) for c in creds]


@system_router.post("", response_model=CredentialResponse, status_code=201)
@authz_policy(SUPER)
async def create_system_credential(
    payload: CredentialCreate,
    reply: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_platform_operator),
    _csrf: None = Depends(verify_csrf),
) -> CredentialResponse:
    if registry.get(payload.definition_key) is None:
        raise HTTPException(
            status_code=400,
            detail=f"unknown definition '{payload.definition_key}'",
        )
    cred = await credential_service.create(
        db,
        CredentialCreation(
            definition_key=payload.definition_key,
            name=payload.normalized_name(),
            data=payload.data,
            expires_on=payload.expires_on,
        ),
        PlatformScope(),
        operator_id=user.id,
    )
    await db.commit()
    await db.refresh(cred)
    reply.headers["ETag"] = etag(cred.updated_at)
    _invalidate_model_clients(payload.definition_key)
    return _to_response(cred)


@system_router.get("/{credential_id}", response_model=CredentialResponse)
@authz_policy(SUPER)
async def get_system_credential(
    credential_id: uuid.UUID,
    reply: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_platform_operator),
) -> CredentialResponse:
    cred = await _load_system(db, credential_id)
    reply.headers["ETag"] = etag(cred.updated_at)
    return _to_response(cred)


@system_router.patch("/{credential_id}", response_model=CredentialResponse)
@authz_policy(SUPER)
async def update_system_credential(
    credential_id: uuid.UUID,
    payload: CredentialUpdate,
    reply: Response,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_platform_operator),
    _csrf: None = Depends(verify_csrf),
    if_match: str = Header("", alias="If-Match"),
) -> CredentialResponse:
    cred = await _load_system(db, credential_id)
    if payload.name is not None:
        from app.schemas.markers import check_reserved_marker

        check_reserved_marker(payload.name, "name")
    await credential_service.update(
        db,
        CredentialPatch(
            credential_id=cred.id,
            actor_user_id=user.id,
            name=payload.name,
            data=payload.data,
            merge_data=payload.merge_data,
            status=payload.status,
            expires_on=payload.expires_on
            if "expires_on" in payload.model_fields_set
            else "unchanged",
        ),
        PlatformScope(),
        if_match=if_match,
    )
    await db.commit()
    await db.refresh(cred)
    reply.headers["ETag"] = etag(cred.updated_at)
    _invalidate_model_clients(cred.definition_key)
    return _to_response(cred)


@system_router.delete("/{credential_id}", status_code=204)
@authz_policy(SUPER)
async def delete_system_credential(
    credential_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(require_platform_operator),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> None:
    cred = await _load_system(db, credential_id)
    await require_unused(db, cred)
    await require_credential_unused(db, cred, authz, viewer_id=user.id)
    await drop_bindings_for(db, cred)
    definition_key = cred.definition_key
    await credential_service.write_audit_log(
        db,
        credential_id=cred.id,
        actor_user_id=user.id,
        action="delete",
    )
    await db.delete(cred)
    await db.commit()
    _invalidate_model_clients(definition_key)


@crud_router.post("/{credential_id}/test", response_model=CredentialTestResponse)
@authz_policy(RES("credential", "can_edit", param="credential_id", min_visible="can_use"))
async def test_credential(
    credential_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> CredentialTestResponse:
    cred, scope = await _load_editable(db, credential_id, context, authz)
    await load_scoped_credential(db, cred.id, scope, for_update=False)
    definition = registry.get(cred.definition_key)
    if definition is None:
        raise HTTPException(
            status_code=400,
            detail=f"definition '{cred.definition_key}' is not registered",
        )
    if definition.scopes == ("tenant",):
        raise HTTPException(403, "회사 검색 설정에서 비용을 확인한 뒤 시험해 주세요.")
    data = await open_values(cred, "probe")
    result = await CredentialTester(tenant_id=context.tenant_id).run(definition, data)
    payload = result.to_dict()
    await credential_service.record_test(db, CredentialTestRecord(cred.id, user.id, payload), scope)
    visible = _visible_test(cred, payload, user.id)
    await db.commit()
    return CredentialTestResponse(**visible)


@crud_router.post("/preview-test", response_model=CredentialTestResponse)
@authz_policy(SELF)
async def preview_test(
    payload: PreviewTestRequest,
    user: CurrentUser = Depends(get_current_user),
    _csrf: None = Depends(verify_csrf),
) -> CredentialTestResponse:
    definition = registry.get(payload.definition_key)
    if definition is None:
        raise HTTPException(
            status_code=400,
            detail=f"unknown definition '{payload.definition_key}'",
        )
    if definition.scopes == ("tenant",):
        raise HTTPException(403, "회사 검색 설정에서 비용을 확인한 뒤 시험해 주세요.")
    result = await CredentialTester().run(definition, payload.data)
    return CredentialTestResponse(**result.to_dict())


@crud_router.post(
    "/{credential_id}/discover-models",
    response_model=list[DiscoveredModelSchema],
)
@authz_policy(RES("credential", "can_use", param="credential_id", min_visible="can_use"))
async def discover_models(
    credential_id: uuid.UUID,
    request: Request,
    kind: Literal["chat", "embedding"] = Query(
        "chat", description="Which models to list: chat models or embedding models (Q14)."
    ),
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    authz: AuthzService = Depends(get_authz),
) -> list[DiscoveredModelSchema]:
    """List models reachable through this Credential.

    Per-provider dispatch lives in ``app.services.model_discovery``. Failures
    bubble up as a 502 with the provider message — credential ``test`` is the
    canonical 'is this key valid' surface, not this endpoint.
    """

    try:
        cred: Credential | None = await _load_owned(db, credential_id, context, authz)
    except AppError as missing:
        if missing.status != 404 or not user.is_super_user:
            raise
        cred = await credential_service.get_system(db, credential_id)
    if cred is None:
        raise credential_not_found()
    try:
        results = await model_discovery.discover_from_credential(db, cred, kind=kind)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=502,
            detail=f"model discovery failed: {exc}",
        ) from exc

    ip, user_agent = _request_meta(request)
    await credential_service.write_audit_log(
        db,
        credential_id=cred.id,
        actor_user_id=user.id,
        action="discover",
        source="api",
        ip=ip,
        user_agent=user_agent,
        metadata={"count": len(results)},
    )
    await db.commit()
    return [DiscoveredModelSchema(**m.to_dict()) for m in results]


@crud_router.get(
    "/{credential_id}/audit-logs",
    response_model=list[CredentialAuditLogResponse],
)
@authz_policy(RES("credential", "can_edit", param="credential_id", min_visible="can_use"))
async def list_audit_logs(
    credential_id: uuid.UUID,
    limit: int = Query(50, ge=1, le=200),
    db: AsyncSession = Depends(get_db),
    context: OrgContext = Depends(get_org_context),
    authz: AuthzService = Depends(get_authz),
) -> list[CredentialAuditLogResponse]:
    cred, scope = await _load_editable(db, credential_id, context, authz)
    logs = await credential_service.list_audit_logs(
        db, CredentialAuditQuery(credential_id, limit), scope
    )
    raw = _reads_raw_text(cred, context.user_id)
    return [
        CredentialAuditLogResponse(
            id=log.id,
            credential_id=log.credential_id,
            actor_user_id=log.actor_user_id,
            action=log.action,
            source=log.source,
            ip=log.ip,
            user_agent=log.user_agent,
            error=log.error if raw else log.error and "<redacted>",
            log_metadata=log.log_metadata if raw else None,
            created_at=log.created_at,
        )
        for log in logs
    ]


router.include_router(catalog_router)
router.include_router(crud_router)
router.include_router(credential_oauth.oauth_router)
router.include_router(credential_oauth.well_known_router)
router.include_router(system_router)
