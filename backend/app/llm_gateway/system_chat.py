"""Builder and Assistant roles use the company's choice, never the carrier agent's model."""

from __future__ import annotations

from typing import TYPE_CHECKING
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from sqlalchemy.ext.asyncio import AsyncSession

from . import transports
from .attempts import Limits
from .contracts import CallSpec, NullLedger, Route
from .credentials import gateway_enabled, guard_for_call, system_catalog_model, system_route
from .lifetime import register_model

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig
    from app.services.system_credential_resolver import ResolvedSystemModel


async def role_route(
    db: AsyncSession, tenant_id: UUID | None, role: ResolvedSystemModel, purpose: str
) -> Route | None:
    if role.provider == "e2e_scripted" or not gateway_enabled(purpose):
        return None
    if tenant_id is None:
        raise ValueError("system model call requires a tenant")
    return system_route(role, await system_catalog_model(db, tenant_id, role))


def role_model(spec: CallSpec, route: Route) -> BaseChatModel:
    limits = Limits(1, 1) if spec.purpose == "skill_eval" else Limits()
    guard = guard_for_call(spec, route, limits=limits, ledger=NullLedger())
    return register_model(transports.direct.chat_model(guard))


def graph_model(cfg: AgentConfig, purpose: str, run_id: str | None) -> BaseChatModel | None:
    if cfg.system_model_route is None:
        return None
    context = cfg.org_context
    spec = CallSpec(
        purpose,
        context.tenant_id,
        context.org_id,
        context.user_id,
        agent_id=UUID(cfg.agent_id) if cfg.agent_id else None,
        run_id=UUID(run_id) if run_id else None,
    )
    return role_model(spec, cfg.system_model_route)
