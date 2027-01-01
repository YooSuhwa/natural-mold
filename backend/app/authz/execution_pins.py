"""Immutable identities of the credentials and resource bindings used by a chat actor."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING, Final
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.credential_binding_scope import account_bindings, available_profile
from app.authz.org_context import OrgContext
from app.authz.tool_definitions import EXECUTION_KEYS, DefinitionPin
from app.models.mcp_server import McpServer
from app.models.resource_credential_binding import ResourceCredentialBinding as Binding
from app.models.tool import Tool

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig


@dataclass(frozen=True, slots=True)
class ResourcePin:
    credential_id: UUID
    revision: str
    kind: str
    resource_id: UUID
    mode: str
    definition: DefinitionPin | None = None
    profile_id: UUID | None = None


CONNECTED: Final = ("active", "auth_needed", "expired")
"""The states of a key that is still the account's, if only after a new sign-in."""

type CredentialPin = tuple[UUID, str] | ResourcePin | DefinitionPin

_RESOURCES: Final[dict[str, type[McpServer] | type[Tool]]] = {
    "mcp_server": McpServer,
    "tool": Tool,
}


def credential_pins(cfg: "AgentConfig") -> tuple[CredentialPin, ...]:
    from app.chat_recovery.identity import CONNECTION_REVISION

    if cfg.execution_credentials:
        return cfg.execution_credentials
    models = [(cfg.resolved_model_credential_id, cfg.resolved_model_credential_version)]
    models.extend(
        (model.get("resolved_credential_id"), model.get("resolved_credential_version"))
        for model in cfg.model_fallback_chain or ()
    )
    result: list[CredentialPin] = [
        (UUID(str(key)), str(version or "")) for key, version in models if key
    ]
    for skill in cfg.agent_skills or ():
        if definition := skill.get("execution_definition"):
            kind, resource_id, version, required = definition
            if kind != "skill" or resource_id != skill.get("id"):
                raise ValueError("invalid skill definition")
            keys = tuple(map(UUID, skill[EXECUTION_KEYS])) if EXECUTION_KEYS in skill else None
            result.append(DefinitionPin(kind, UUID(resource_id), version, required, keys))
    for tool in cfg.tools_config:
        pin = None
        if definition := tool.get("execution_definition"):
            kind, resource_id, version, required = definition
            pin = DefinitionPin(kind, UUID(resource_id), version, required)
        key = tool.get("credential_id")
        if not key:
            if pin:
                result.append(pin)
            continue
        revision = tool.get("execution_credential_revision") or tool.get(CONNECTION_REVISION)
        server = tool.get("mcp_server_id")
        result.append(
            ResourcePin(
                UUID(str(key)),
                str(revision or ""),
                "mcp_server" if server else "tool",
                UUID(str(server or tool.get("tool_id"))),
                str(
                    tool.get("execution_credential_mode")
                    or tool.get("credential_mode")
                    or ("per_user" if tool.get("profile_id") else "shared")
                ),
                pin,
                UUID(str(tool["profile_id"])) if tool.get("profile_id") else None,
            )
        )
    return tuple(dict.fromkeys(result))


def definition_pins(pins: tuple[CredentialPin, ...]) -> list[DefinitionPin]:
    return [p for p in pins if isinstance(p, DefinitionPin)] + [
        p.definition for p in pins if isinstance(p, ResourcePin) and p.definition
    ]


async def bindings_current(
    db: AsyncSession,
    ctx: OrgContext,
    subject: UUID,
    pins: Collection[ResourcePin],
    *,
    again: bool = False,
) -> bool:
    """Whether every resource still uses the account it was pinned with, or with ``again``
    whether none was disconnected from it. It may use another one by now.

    The resources are held first, in the order of their ids, and then their connections. All
    the tools of one server share its pin, and it is asked for once.
    """
    if any(pin.kind not in _RESOURCES for pin in pins):
        return False
    for kind, model in _RESOURCES.items():
        wanted = {
            (pin.resource_id, pin.mode, pin.profile_id, pin.credential_id)
            for pin in pins
            if pin.kind == kind
        }
        if not wanted:
            continue
        rows = await db.scalars(
            select(model)
            .where(model.id.in_({resource_id for resource_id, *_ in wanted}))
            .order_by(model.id)
            .execution_options(populate_existing=True)
            .with_for_update()
        )
        resources = {row.id: row for row in rows if _in_scope(ctx, row)}
        personal = {resource_id for resource_id, mode, *_ in wanted if mode == "per_user"}
        accounts = await _accounts(db, ctx, subject, kind, personal)
        for resource_id, mode, profile_id, credential_id in wanted:
            resource = resources.get(resource_id)
            if resource is None:
                return False
            if again:
                mine = {key for (one, _), key in accounts.items() if one == resource_id}
                if not (credential_id in mine if mode == "per_user" else resource.credential_id):
                    return False
                continue
            if resource.credential_mode != mode:
                return False
            if mode == "shared":
                current = resource.credential_id
            else:
                current = accounts.get((resource_id, profile_id))
            if current != credential_id:
                return False
    return True


def _in_scope(ctx: OrgContext, row: McpServer | Tool) -> bool:
    return (row.tenant_id, row.org_id) == (ctx.tenant_id, ctx.org_id) or (
        row.is_system and row.tenant_id is None and row.org_id is None
    )


async def _accounts(
    db: AsyncSession, ctx: OrgContext, subject: UUID, kind: str, resources: Collection[UUID]
) -> dict[tuple[UUID, UUID | None], UUID]:
    """The credential of each connection by its resource and profile. The default connection
    of a resource is also found without a profile."""
    if not resources:
        return {}
    rows = await db.execute(
        select(Binding.resource_id, Binding.profile_id, Binding.is_default, Binding.credential_id)
        .where(
            account_bindings(ctx, subject),
            Binding.resource_type == kind,
            Binding.resource_id.in_(resources),
            available_profile(),
        )
        .order_by(Binding.id)
        .with_for_update()
    )
    found: dict[tuple[UUID, UUID | None], UUID] = {}
    for resource_id, profile_id, is_default, credential_id in rows:
        if profile_id is not None:
            found[resource_id, profile_id] = credential_id
        if is_default:
            found[resource_id, None] = credential_id
    return found
