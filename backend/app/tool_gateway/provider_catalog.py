from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.connection_pins import profile_for
from app.authz.credential_binding_scope import my_profiles
from app.authz.org_context import OrgContext
from app.config import settings
from app.connections.contracts import ConnectionProvider, ProviderTool
from app.connections.registry import external_providers, validated_tools
from app.connections.service import enabled_in, provider_enabled
from app.guardrails.policy import tool_risk_from_settings
from app.models.connection_profile import ConnectionProfile
from app.models.organization import Tenant
from app.tool_gateway.contracts import ToolDescriptor
from app.tool_gateway.executors.common import descriptor, fingerprint
from app.tool_gateway.names import with_key
from app.tools.keys import ToolRef, provider_key
from app.tools.risk import ToolRiskLevel, coerce_tool_risk, risk_metadata_dict
from app.tools.tiers import TierInfo, base_tier

_ACCOUNT_FIELDS = frozenset(
    {
        "profile_id",
        "external_account_ref",
        "account_id",
        "credential_id",
        "connection_id",
    }
)


@dataclass(frozen=True, slots=True)
class ProviderEntry:
    service: str
    definition: str
    source: str
    action: ProviderTool

    @property
    def key(self) -> str:
        return provider_key(self.service, self.definition, self.action.key)

    @property
    def call_name(self) -> str:
        return with_key(self.action.key, "provider", self.key)

    @property
    def description(self) -> str:
        return f"{self.action.name} · {self.action.description}"

    @property
    def level(self) -> ToolRiskLevel:
        if self.action.read_only and not base_tier(
            ToolRiskLevel.READ_ONLY, self.action.key, description=self.description
        ):
            return ToolRiskLevel.READ_ONLY
        return ToolRiskLevel.EXTERNAL_MUTATION

    @property
    def tool(self) -> ToolDescriptor:
        return descriptor(
            "provider",
            key=self.key,
            name=self.call_name,
            source=self.action.key,
            description=self.description,
            schema={"type": "object", "properties": {}, **self.action.input_schema},
            risk=coerce_tool_risk(risk_metadata_dict(self.level)),
            account_kind="provider",
            destination=[self.service, self.definition],
            definition=[self.action.key, self.action.read_only],
        )

    @property
    def info(self) -> TierInfo:
        tier = base_tier(self.level, self.action.key, description=self.tool.description)
        return TierInfo(tier, None, tier, self.tool.definition_fingerprint)

    @property
    def ref(self) -> ToolRef:
        return ToolRef(
            self.key,
            self.call_name,
            source=self.source,
            label=self.action.name,
            **self.info.config(),
        )


def selects_account(args: Mapping[str, Any]) -> bool:
    return not _ACCOUNT_FIELDS.isdisjoint(args)


def _entries(provider: ConnectionProvider) -> Iterable[ProviderEntry]:
    if not {"catalog", "delegated"}.issubset(provider.capabilities):
        return
    for definition, title in provider.definitions.items():
        actions = validated_tools(provider, definition, provider.policy_tools(definition))
        for action in actions:
            if selects_account(action.input_schema.get("properties") or {}):
                continue
            yield ProviderEntry(provider.key, definition, f"{provider.name} · {title}", action)


def registered_entry(key: str) -> ProviderEntry | None:
    if not settings.connection_profiles_enabled:
        return None
    for provider in external_providers():
        if key.startswith(f"provider:{provider.key}:"):
            return next((entry for entry in _entries(provider) if entry.key == key), None)
    return None


async def available_entry(db: AsyncSession, tenant_id: UUID, key: str) -> ProviderEntry | None:
    entry = registered_entry(key)
    if entry and await provider_enabled(db, tenant_id, entry.service):
        return entry
    return None


async def catalog_tools(db: AsyncSession, tenant_id: UUID) -> list[ProviderEntry]:
    if not settings.connection_profiles_enabled or not (providers := external_providers()):
        return []
    policy = await db.scalar(
        select(Tenant.settings).where(Tenant.id == tenant_id, Tenant.status == "active")
    )
    return [
        entry
        for provider in providers
        if enabled_in(policy, provider.key)
        for entry in _entries(provider)
    ]


def profile_revision(profile: ConnectionProfile) -> str:
    return fingerprint(
        [
            profile.id,
            profile.provider_key,
            profile.definition_key,
            profile.credential_revision,
            profile.external_account_ref,
        ]
    )


def _owned_profiles(ctx: OrgContext) -> Select[tuple[ConnectionProfile]]:
    return (
        select(ConnectionProfile)
        .where(
            my_profiles(ctx),
            ConnectionProfile.status.in_(("active", "auth_needed")),
            ConnectionProfile.provider_key != "moldy",
        )
        .execution_options(populate_existing=True)
    )


async def selected_provider_profile(
    db: AsyncSession, ctx: OrgContext, key: str, profile_id: str | None
) -> ConnectionProfile | None:
    entry = await available_entry(db, ctx.tenant_id, key)
    if not entry:
        return None
    existing = profile_for("provider", key)
    try:
        pin = UUID(profile_id) if profile_id is not None else existing
    except ValueError:
        return None
    if existing and pin != existing:
        return None
    return await db.scalar(
        _owned_profiles(ctx).where(
            ConnectionProfile.status == "active",
            ConnectionProfile.provider_key == entry.service,
            ConnectionProfile.definition_key == entry.definition,
            ConnectionProfile.id == pin if pin else ConnectionProfile.is_default.is_(True),
        )
    )


async def provider_configs(
    db: AsyncSession,
    ctx: OrgContext,
    agent_id: UUID,
    conversation_id: str | None,
) -> list[dict[str, Any]]:
    from app.chat_recovery.identity import CONNECTION_REVISION

    tools = await catalog_tools(db, ctx.tenant_id)
    if not tools:
        return []
    owned: dict[tuple[str, str], list[ConnectionProfile]] = {}
    for row in await db.scalars(_owned_profiles(ctx)):
        owned.setdefault((row.provider_key, row.definition_key), []).append(row)
    if not owned:
        return []
    policy = await tool_risk_from_settings(
        db,
        ctx.tenant_id,
        await db.scalar(select(Tenant.settings).where(Tenant.id == ctx.tenant_id)),
    )
    configs = []
    for entry in tools:
        accounts = owned.get((entry.service, entry.definition))
        if not accounts or (policy and policy.blocks(entry.ref, entry.level)):
            continue
        pin = profile_for("provider", entry.key)
        chosen = next((row for row in accounts if (row.id == pin if pin else row.is_default)), None)
        if pin and not chosen:
            continue
        configs.append(
            {
                "definition_key": "provider",
                "resource_key": entry.key,
                "provider_key": entry.service,
                "provider_definition_key": entry.definition,
                "provider_tool_key": entry.action.key,
                "profile_id": str(chosen.id) if chosen else None,
                "connection_required": chosen is None or chosen.status != "active",
                CONNECTION_REVISION: profile_revision(chosen) if chosen else None,
                "name": entry.action.name,
                "call_name": entry.call_name,
                "description": entry.action.description,
                "parameters": {},
                "agent_id": str(agent_id),
                "tenant_id": str(ctx.tenant_id),
                "org_id": str(ctx.org_id),
                "user_id": str(ctx.user_id),
                "scope_user_id": str(ctx.user_id),
                "credential_subject_user_id": str(ctx.user_id),
                "conversation_id": conversation_id,
                **entry.info.config(),
            }
        )
    return configs
