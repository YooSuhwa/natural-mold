"""Bind an explicitly configured middleware model to the room actor's provider route."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any
from uuid import UUID

from sqlalchemy import func, select

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.middleware_registry import never_runs
from app.authz.company_catalog import model_scope
from app.authz.run_decisions import fresh_run_decision_scope
from app.database import tenant_session
from app.error_codes import agent_not_found
from app.models.model import Model

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.agent_runtime.room_call_guard import RoomCallGuard
    from app.agent_runtime.room_credentials import RoomActorPolicy
    from app.agent_runtime.runtime_config import AgentConfig
    from app.authz.room_execution_context import RoomExecutionContext


@dataclass(frozen=True, slots=True)
class RoomAuxiliaryRoute:
    provider: str
    model_name: str
    base_url: str | None = field(repr=False)

    async def catalog_id(self, db: AsyncSession, tenant_id: UUID) -> UUID:
        from app.agent_runtime.room_model_route import room_model_base_url

        default_url = room_model_base_url(self.provider, None) or ""
        row_url = func.coalesce(func.nullif(Model.base_url, ""), default_url)
        actual_url = room_model_base_url(self.provider, self.base_url) or ""
        ids = (
            await db.scalars(
                select(Model.id)
                .where(
                    model_scope(tenant_id),
                    Model.kind == "chat",
                    Model.provider == self.provider,
                    Model.model_name == self.model_name,
                    func.rtrim(row_url, "/") == actual_url.rstrip("/"),
                )
                .limit(2)
            )
        ).all()
        if len(ids) != 1:
            raise agent_not_found()
        return ids[0]

    async def recheck(
        self,
        db: AsyncSession,
        context: RoomExecutionContext,
        actor: RoomActorPolicy,
        model_id: UUID | None,
    ) -> None:
        from app.agent_runtime.room_model_connections import require_room_model_catalog

        # A deleted model cannot turn into an unregistered alias on the next send.
        if model_id is None or await self.catalog_id(db, context.tenant_id) != model_id:
            raise agent_not_found()
        with fresh_run_decision_scope(consistency="HIGHER_CONSISTENCY"):
            await require_room_model_catalog(
                db, AgentCredentialAccess(context, actor.identity), (model_id,)
            )


@dataclass(slots=True)
class RoomAuxiliaryModels:
    guard: RoomCallGuard
    routes: dict[str, tuple[UUID, RoomAuxiliaryRoute | None]]

    def bind(self, name: str, model: BaseChatModel) -> BaseChatModel:
        model_id, route = self.routes[name]
        return self.guard.model(model, model_id, auxiliary_model=route)


def moderation_model_name(params: dict[str, Any]) -> str:
    return params.get("model", "omni-moderation-latest")


async def room_auxiliary_models(
    configs: list[dict[str, Any]], cfg: AgentConfig, guard: RoomCallGuard
) -> RoomAuxiliaryModels:
    bindings = RoomAuxiliaryModels(guard, {})
    primary = guard.policy.models[0]
    pending: dict[str, RoomAuxiliaryRoute] = {}
    for config in configs:
        kind = str(config.get("type"))
        if never_runs(kind):
            continue
        params = config.get("params") or {}
        names = (
            (f"openai:{moderation_model_name(params)}",)
            if kind == "openai_moderation"
            else (params.get("model"), params.get("fallback_model"))
        )
        for name in names:
            if name is None:
                continue  # LangChain uses the already guarded request model.
            if not isinstance(name, str) or ":" not in name:
                raise agent_not_found()
            provider, model_name = name.split(":", 1)
            if provider != cfg.provider:
                raise agent_not_found()
            pin = next(
                (
                    p
                    for p in guard.policy.models
                    if p.model_name == model_name
                    and p.provider == provider
                    and p.route_digest == primary.route_digest
                    and p.credential_id == primary.credential_id
                ),
                None,
            )
            if pin is not None:
                bindings.routes[name] = (pin.model_id, None)
            else:
                pending[name] = RoomAuxiliaryRoute(provider, model_name, cfg.base_url)
    if pending:
        async with tenant_session(guard.context) as db:
            for name, route in pending.items():
                bindings.routes[name] = (await route.catalog_id(db, guard.context.tenant_id), route)
    return bindings
