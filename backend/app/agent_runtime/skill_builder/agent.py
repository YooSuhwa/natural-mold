from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from decimal import Decimal

from langchain_core.language_models import BaseChatModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.model_factory import create_chat_model
from app.services.system_credential_resolver import ResolvedSystemModel, resolve_system_model


@dataclass(frozen=True, slots=True)
class SkillBuilderChatModel:
    model: BaseChatModel
    model_name: str
    catalog: ResolvedSystemModel | None = field(default=None, repr=False)
    settle: Callable[[object, Decimal | None], Awaitable[None]] | None = None


async def build_skill_builder_chat_model(
    db: AsyncSession, *, single_send: bool = False
) -> SkillBuilderChatModel:
    resolved = await resolve_system_model(db, "text_primary")
    return SkillBuilderChatModel(
        model=create_chat_model(
            resolved.provider,
            resolved.model_name,
            api_key=resolved.api_key,
            base_url=resolved.base_url,
            _moldy_single_send=single_send,
        ),
        model_name=resolved.model_name,
        catalog=ResolvedSystemModel(
            resolved.provider,
            resolved.model_name,
            None,
            resolved.base_url,
            resolved.tenant_credential,
        ),
    )


async def build_skill_builder_model(db: AsyncSession) -> BaseChatModel:
    return (await build_skill_builder_chat_model(db)).model
