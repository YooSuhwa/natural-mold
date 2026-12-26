from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_resolution import usable_chat_key
from app.authz import audit_actions
from app.authz.error_codes import authorization_error
from app.exceptions import AppError
from app.llm_gateway.health import RouteHealth, RouteStatus
from app.llm_gateway.registry import catalog_targets, routes_for, target_usable
from app.models.credential import Credential
from app.models.llm_route import LlmRoute
from app.models.model import Model
from app.models.organization import Tenant
from app.schemas.model_routes import LiveState, RouteInput, RouteList, RouteUpdate, RouteView
from app.services.tenants.catalog_common import TenantCatalogMutation, lock_for_write, record
from app.services.tenants.versioning import bump_timestamp, require_current_version, utc_timestamp


async def company_model(db: AsyncSession, tenant_id: UUID, model_id: UUID) -> Model:
    model = await db.scalar(select(Model).where(Model.id == model_id, Model.tenant_id == tenant_id))
    if model is None:
        raise authorization_error("not_found")
    return model


def live_status(statuses: list[RouteStatus]) -> LiveState:
    if not statuses:
        return LiveState()
    current = next((s for s in statuses if s.live_state != "closed"), statuses[0])
    return LiveState.model_validate(current)


async def read_routes(db: AsyncSession, tenant: Tenant, model_id: UUID) -> RouteList:
    model = await company_model(db, tenant.id, model_id)
    routes = (await routes_for(db, tenant.id, [model_id])).get(model_id, [])
    targets = (await catalog_targets(db, [model], {model_id: routes}))[model_id]
    statuses, token = await RouteHealth().snapshot(targets)
    return RouteList(
        items=[
            RouteView(
                id=row.id,
                row_version=row.row_version,
                provider=row.provider,
                model_name=row.model_name,
                credential_id=row.credential_id,
                base_url=row.base_url,
                enabled=row.enabled,
                priority=row.priority,
                **LiveState.model_validate(statuses[i]).model_dump(),
            )
            for i, row in enumerate(routes)
        ],
        updated_at=utc_timestamp(tenant.updated_at),
        health=live_status(statuses),
        health_version=token,
    )


def _target(row: RouteInput | LlmRoute) -> tuple[UUID, str | None]:
    return row.credential_id, row.base_url


async def _validate(db: AsyncSession, model: Model, items: list[RouteInput]) -> None:
    if len({_target(item) for item in items}) != len(items):
        raise AppError(
            code="validation_error", status=422, message="같은 키와 주소가 이미 있습니다."
        )
    credentials = {
        row.id: row
        for row in await db.scalars(
            select(Credential)
            .where(
                Credential.tenant_id == model.tenant_id,
                Credential.scope == "tenant",
                Credential.org_id.is_(None),
                Credential.id.in_({item.credential_id for item in items}),
            )
            .order_by(Credential.id)
            .with_for_update()
        )
    }
    for item in items:
        credential = credentials.get(item.credential_id)
        if credential is None or not target_usable(item, credential, model):
            raise AppError(
                code="validation_error",
                status=422,
                message="이 모델에 사용할 회사 키와 주소를 선택해 주세요.",
            )
        if item.provider == "openai_compatible" and await usable_chat_key(credential, item) is None:
            raise AppError(
                code="validation_error",
                status=422,
                message="키에 등록한 모델 서버 주소를 입력해 주세요.",
            )


async def replace_routes(
    mutation: TenantCatalogMutation,
    tenant_id: UUID,
    model_id: UUID,
    payload: RouteUpdate,
    if_match: str | None,
) -> RouteList:
    db = mutation.db
    tenant = (await lock_for_write(mutation, tenant_id)).tenant
    model = await company_model(db, tenant_id, model_id)
    require_current_version(tenant.updated_at, if_match)
    await _validate(db, model, payload.items)
    current = (await routes_for(db, tenant_id, [model_id])).get(model_id, [])
    previous = {_target(row): row for row in current}
    changed = False
    for item in payload.items:
        row = previous.pop(_target(item), None)
        if row is None:
            db.add(LlmRoute(tenant_id=tenant.id, model_id=model_id, **item.model_dump()))
            changed = True
        elif any(getattr(row, key) != value for key, value in item.model_dump().items()):
            row.priority, row.enabled = item.priority, item.enabled
            row.provider, row.model_name = item.provider, item.model_name
            row.row_version += 1
            changed = True
    for row in previous.values():
        await db.delete(row)
    if changed or previous:
        tenant.updated_at = bump_timestamp(tenant.updated_at)
        await record(
            mutation,
            tenant,
            audit_actions.TENANT_CATALOG_UPDATE,
            ("model", model_id, model.display_name),
            {
                "change": "model_routes",
                "routes": [
                    {
                        "credential_id": str(item.credential_id),
                        "priority": item.priority,
                        "enabled": item.enabled,
                    }
                    for item in payload.items
                ],
            },
        )
    await db.commit()
    return await read_routes(db, tenant, model_id)
