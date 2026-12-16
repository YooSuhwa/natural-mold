"""Explicit opt-out for clean fixture tenants testing pre-inspection queue and fork protocols."""

from uuid import UUID

from pydantic import JsonValue
from sqlalchemy import Update, update

from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig


def legacy_chat_settings() -> dict[str, JsonValue]:
    return {
        SETTINGS_KEY: ConversationGateConfig(web_mode="off").model_dump(),
        WEB_PUBLISHED_KEY: False,
    }


def opt_out_of_chat_gate(*tenant_ids: UUID) -> Update:
    return update(Tenant).where(Tenant.id.in_(tenant_ids)).values(settings=legacy_chat_settings())
