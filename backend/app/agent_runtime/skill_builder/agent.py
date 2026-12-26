from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal
from uuid import UUID

from langchain_core.language_models import BaseChatModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.model_factory import create_chat_model
from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.system_chat import role_model, role_route
from app.services.system_credential_resolver import ResolvedSystemModel, resolve_system_model


@dataclass(frozen=True, slots=True)
class SkillBuilderChatModel:
    model: BaseChatModel
    model_name: str
    catalog: ResolvedSystemModel | None = field(default=None, repr=False)
    settle: Callable[[object, Decimal | None], Awaitable[None]] | None = None


async def build_skill_builder_chat_model(
    db: AsyncSession, *, tenant_id: UUID | None, single_send: bool = False
) -> SkillBuilderChatModel:
    resolved = await resolve_system_model(db, "text_primary", tenant_id=tenant_id)
    route = await role_route(db, tenant_id, resolved, "skill_eval")
    if route is not None and tenant_id is not None:
        model = role_model(CallSpec("skill_eval", tenant_id), route)
    else:
        model = create_chat_model(
            resolved.provider,
            resolved.model_name,
            api_key=resolved.api_key,
            base_url=resolved.base_url,
            _moldy_single_send=single_send,
        )
    return SkillBuilderChatModel(
        model=model,
        model_name=resolved.model_name,
        catalog=ResolvedSystemModel(
            resolved.provider,
            resolved.model_name,
            None,
            resolved.base_url,
            resolved.tenant_credential,
        ),
    )
