from __future__ import annotations

from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only

from app.credentials import boundary
from app.credentials.company_use import company_credential_usable, is_company_credential
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY
from app.database import tenant_session
from app.exceptions import AppError
from app.llm_authz.contract import HOSTS
from app.models.credential import Credential
from app.models.llm_route import LlmRoute
from app.models.model import Model
from app.outbound.hosts import host_allowed, host_of
from app.schemas.model_routes import RouteInput

from .capabilities import catalog_details
from .contracts import CallSpec, Route
from .health import EndpointOnly, RouteHealth, Selection, Target, unavailable

if TYPE_CHECKING:
    from app.agent_runtime.credential_access import AgentCredentialAccess
    from app.agent_runtime.runtime_config import AgentConfig
    from app.models.agent import Agent


async def routes_for(
    db: AsyncSession, tenant_id: UUID, model_ids: Iterable[UUID]
) -> dict[UUID, list[LlmRoute]]:
    ids = set(model_ids)
    if not ids:
        return {}
    values = await db.scalars(
        select(LlmRoute)
        .join(Model, Model.id == LlmRoute.model_id)
        .where(LlmRoute.tenant_id == tenant_id, Model.tenant_id == tenant_id, Model.id.in_(ids))
        .order_by(LlmRoute.priority, LlmRoute.id)
    )
    groups: dict[UUID, list[LlmRoute]] = {}
    for row in values:
        groups.setdefault(row.model_id, []).append(row)
    return groups


async def catalog_targets(
    db: AsyncSession,
    models: Iterable[Model],
    registered: dict[UUID, list[LlmRoute]],
    *,
    org_id: UUID | None = None,
) -> dict[UUID, list[Target]]:
    from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, designations
    from app.models.organization import Tenant

    catalog = list(models)
    defaults = {
        m.default_credential_id
        for m in catalog
        if m.default_credential_id and not registered.get(m.id)
    }
    owners = {}
    if defaults:
        owners = {
            row.id: (row.scope, row.tenant_id)
            for row in await db.execute(
                select(Credential.id, Credential.scope, Credential.tenant_id).where(
                    Credential.id.in_(defaults),
                    Credential.org_id.is_(None),
                    Credential.user_id.is_(None),
                )
            )
        }
    grants = {}
    if org_id:
        companies = {m.tenant_id for m in catalog if m.tenant_id}
        if companies:
            for settings in await db.scalars(
                select(Tenant.settings).where(Tenant.id.in_(companies))
            ):
                grants.update(designations(settings, CREDENTIAL_ORGS_KEY))
    result: dict[UUID, list[Target]] = {}
    for model in catalog:
        routes = registered.get(model.id)
        if routes:
            result[model.id] = [
                r
                for r in routes
                if not org_id or (r.enabled and org_id in grants.get(r.credential_id, ()))
            ]
            continue
        credential = model.default_credential_id
        owns_key = (
            (not credential or owners.get(credential) == ("platform", None))
            if model.tenant_id is None
            else (
                credential
                and owners.get(credential) == ("tenant", model.tenant_id)
                and (not org_id or org_id in grants.get(credential, ()))
            )
        )
        target = Route if owns_key else EndpointOnly
        result[model.id] = [
            target(
                model.provider,
                model.model_name,
                "",
                base_url=model.base_url,
                model_id=model.id,
                credential_id=credential if owns_key else None,
            )
        ]
    return result


def target_usable(
    target: RouteInput | LlmRoute, credential: Credential | None, model: Model
) -> bool:
    if (
        credential is None
        or model.tenant_id is None
        or not is_company_credential(credential, model.tenant_id)
        or credential.id != target.credential_id
        or credential.status != "active"
        or credential.definition_key != PROVIDER_TO_DEFINITION_KEY.get(target.provider)
        or (target.provider, target.model_name) != (model.provider, model.model_name)
    ):
        return False
    host = host_of(target.base_url) if target.base_url else HOSTS.get(target.provider)
    if target.provider == "openrouter" and not host:
        host = "openrouter.ai"
    if not host:
        return False
    if credential.allowed_hosts:
        return host_allowed(host, credential.allowed_hosts)
    return (
        target.provider == "openai_compatible"
        or host == HOSTS.get(target.provider)
        or (target.provider == "openrouter" and host == "openrouter.ai")
    )


async def require_unused(db: AsyncSession, credential: Credential) -> None:
    routes = await db.scalars(
        select(LlmRoute)
        .where(
            LlmRoute.credential_id == credential.id,
            LlmRoute.tenant_id == credential.tenant_id,
        )
        .order_by(LlmRoute.model_id, LlmRoute.priority, LlmRoute.id)
    )
    references = [
        {
            "id": str(row.id),
            "model_id": str(row.model_id),
            "model_name": row.model_name,
            "priority": row.priority,
        }
        for row in routes
    ]
    if references:
        raise AppError(
            code="credential_in_use",
            status=409,
            message="이 키를 사용하는 모델 경로를 먼저 변경해 주세요.",
            details={"routes": references},
        )


@dataclass(frozen=True, slots=True)
class Binding:
    row: LlmRoute
    credential: Credential = field(repr=False)
    key: str = field(repr=False)
    model: Model

    def catalog(self) -> dict[str, Any]:
        return {
            **catalog_details(self.model),
            "registered_route_id": str(self.row.id),
            "registered_route_version": self.row.row_version,
            "model_default_credential_id": (
                str(self.model.default_credential_id) if self.model.default_credential_id else None
            ),
        }

    def candidate(self) -> dict[str, Any]:
        return {
            "provider": self.row.provider,
            "model_name": self.row.model_name,
            "base_url": self.row.base_url,
            "model_id": str(self.row.model_id),
            "api_key": self.key,
            "resolved_credential_id": str(self.credential.id),
            "resolved_credential_version": self.credential.updated_at.isoformat(),
            "catalog": self.catalog(),
        }


async def registered_bindings(
    db: AsyncSession,
    model: Model,
    agent: Agent,
    access: AgentCredentialAccess,
    *,
    backup: bool = False,
    redaction: bool = False,
) -> list[Binding] | None:
    """Only a model with no registered rows may fall back to the existing key policy.

    A run leaves out a ``backup`` model whose keys have all expired and refuses its own model."""
    from app.agent_runtime.credential_resolution import _company_usable

    return await _bindings(
        db,
        model,
        access.context.tenant_id,
        lambda credential: _company_usable(db, credential, agent, access),
        permits=access.permits_connection,
        backup=backup,
        redaction=redaction,
    )


async def _bindings(
    db: AsyncSession,
    model: Model,
    tenant_id: UUID,
    can_use: Callable[[Credential], Awaitable[bool]],
    *,
    permits: Callable[[UUID], bool] | None = None,
    backup: bool = False,
    redaction: bool = False,
) -> list[Binding] | None:
    from app.agent_runtime.credential_resolution import usable_chat_key

    if not isinstance(model, Model) or model.tenant_id != tenant_id:
        return None
    routes = (await routes_for(db, tenant_id, [model.id])).get(model.id)
    if not routes:
        return None
    eligible = [
        row for row in routes if row.enabled and (permits is None or permits(row.credential_id))
    ]
    if not eligible:
        return []
    credentials = {
        key.id: key
        for key in await db.scalars(
            select(Credential).where(
                Credential.id.in_({row.credential_id for row in eligible}),
                Credential.tenant_id == tenant_id,
                Credential.scope == "tenant",
                Credential.org_id.is_(None),
                Credential.user_id.is_(None),
                Credential.status == "active",
            )
        )
    }
    bound: list[Binding] = []
    expired: Credential | None = None
    for row in eligible:
        cred = credentials.get(row.credential_id)
        if not cred or not target_usable(row, cred, model):
            continue
        if not await can_use(cred):
            continue
        if boundary.has_expired(cred) and not redaction:
            expired = cred
            continue
        key = await usable_chat_key(cred, row, redaction=redaction)
        if key is not None:
            bound.append(Binding(row, cred, key, model))
    if expired is not None and not bound and not backup:
        boundary.require_current(expired)
    return bound


async def resolve_chat_key(
    db: AsyncSession,
    agent: Agent,
    access: AgentCredentialAccess,
    resolver: Callable[[AsyncSession, Agent, AgentCredentialAccess], Awaitable[str | None]],
) -> tuple[str | None, list[Binding]]:
    from app.agent_runtime.credential_resolution import LLMCredentialRequiredError, _used

    model = getattr(agent, "model", None)
    if model is not None and not getattr(agent, "llm_credential_id", None):
        registered = await registered_bindings(db, model, agent, access)
        if registered is not None:
            if not registered:
                raise LLMCredentialRequiredError(
                    "이 모델에 사용할 수 있는 경로가 없습니다. 회사 키와 허용 조직을 확인해 주세요."
                )
            _used(registered[0].credential)
            return registered[0].key, registered
    return await resolver(db, agent, access), []


def apply_bindings(cfg: AgentConfig, registered: list[Binding]) -> None:
    """Materialize the authorized routes before credential pinning and secret collection."""
    if not registered or str(registered[0].row.model_id) != cfg.model_id:
        return
    first, *remaining = registered
    cfg.base_url = first.row.base_url
    cfg.api_key = first.key
    cfg.llm_credential_scope = "tenant"
    cfg.provider_api_keys = {**(cfg.provider_api_keys or {}), cfg.provider: first.key}
    cfg.resolved_model_credential_id = str(first.credential.id)
    cfg.resolved_model_credential_version = first.credential.updated_at.isoformat()
    cfg.model_catalog = first.catalog()
    alternatives = [item.candidate() for item in remaining]
    cfg.model_fallback_chain = alternatives + (cfg.model_fallback_chain or []) or None


async def service_route(spec: CallSpec, route: Route) -> tuple[Route, Selection | None]:
    """Pick once for a service; a separate key or address fixed by policy stays pinned."""
    org_id, user_id = spec.org_id, spec.user_id
    if not (route.model_id and route.credential_id and org_id and user_id):
        return route, None
    if spec.purpose in {
        "room_router",
        "image_description",
        "model_test",
        "moderation",
        "skill_eval_paid",
    }:
        return route, None
    async with tenant_session(spec) as db:
        model = await db.scalar(
            select(Model).where(
                Model.id == route.model_id,
                Model.tenant_id == spec.tenant_id,
                Model.default_credential_id == route.credential_id,
                Model.provider == route.provider,
                Model.model_name == route.model_name,
                Model.base_url == route.base_url,
            )
        )
        if model is None:
            return route, None
        bound = await _bindings(
            db,
            model,
            spec.tenant_id,
            lambda credential: company_credential_usable(
                db,
                credential,
                user_id=user_id,
                org_id=org_id,
                tenant_id=spec.tenant_id,
            ),
        )
        if bound is None:
            return route, None
        choices = [
            replace(
                route,
                credential_id=item.credential.id,
                api_key=item.key,
                base_url=item.row.base_url,
                registration_id=item.row.id,
                registration_version=item.row.row_version,
                credential_version=item.credential.updated_at.isoformat(),
            )
            for item in bound
        ]
    selected = await RouteHealth().select(choices)
    if selected is None:
        raise unavailable()
    return choices[selected.index], selected


async def require_current_key(spec: CallSpec, route: Route) -> None:
    """A key without a registered route is opened once per run, so ask again before each send."""
    async with tenant_session(spec) as db:
        credential = await db.get(Credential, route.credential_id)
        if credential is not None:
            boundary.require_current(credential)


async def require_current(spec: CallSpec, route: Route) -> None:
    """A prepared client must not outlive its registered destination or credential."""
    from app.credentials.company_use import designated_to

    async with tenant_session(spec) as db:
        pair = (
            await db.execute(
                select(LlmRoute, Credential, Model)
                .join(Credential, Credential.id == LlmRoute.credential_id)
                .join(Model, Model.id == LlmRoute.model_id)
                .options(
                    load_only(
                        Credential.id,
                        Credential.definition_key,
                        Credential.status,
                        Credential.tenant_id,
                        Credential.user_id,
                        Credential.org_id,
                        Credential.scope,
                        Credential.allowed_hosts,
                        Credential.updated_at,
                        Credential.expires_on,
                        raiseload=True,
                    )
                )
                .where(
                    LlmRoute.id == route.registration_id,
                    LlmRoute.tenant_id == spec.tenant_id,
                    LlmRoute.row_version == route.registration_version,
                    LlmRoute.enabled.is_(True),
                    LlmRoute.provider == route.provider,
                    LlmRoute.model_name == route.model_name,
                    LlmRoute.base_url == route.base_url,
                    Credential.id == route.credential_id,
                    Credential.tenant_id == spec.tenant_id,
                    Model.id == route.model_id,
                    Model.tenant_id == spec.tenant_id,
                )
            )
        ).one_or_none()
        if pair is not None:
            row, credential, model = pair
            if (
                credential.updated_at.isoformat() == route.credential_version
                and target_usable(row, credential, model)
                and spec.org_id
                and await designated_to(db, credential, spec.org_id)
            ):
                boundary.require_current(credential)
                return
    raise AppError(
        code="llm_route_changed",
        status=409,
        message="모델 경로나 키가 변경되었습니다. 실행을 다시 시작해 주세요.",
    )
