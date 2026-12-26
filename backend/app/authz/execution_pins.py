"""Immutable identities of the credentials and resource bindings used by a chat actor."""

from dataclasses import dataclass
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.credential_binding_scope import selected_binding
from app.authz.org_context import OrgContext
from app.authz.tool_definitions import DefinitionPin
from app.models.mcp_server import McpServer
from app.models.resource_credential_binding import ResourceCredentialBinding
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


type CredentialPin = tuple[UUID, str] | ResourcePin | DefinitionPin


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
            result.append(DefinitionPin(kind, UUID(resource_id), version, required))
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


async def binding_current(
    db: AsyncSession, ctx: OrgContext, subject: UUID, pin: ResourcePin
) -> bool:
    if pin.kind == "tool":
        resource = await db.get(Tool, pin.resource_id, with_for_update=True, populate_existing=True)
    elif pin.kind == "mcp_server":
        resource = await db.get(
            McpServer, pin.resource_id, with_for_update=True, populate_existing=True
        )
    else:
        return False
    if not resource or resource.credential_mode != pin.mode:
        return False
    if (resource.tenant_id, resource.org_id) != (ctx.tenant_id, ctx.org_id) and not (
        resource.is_system and resource.tenant_id is None and resource.org_id is None
    ):
        return False
    if pin.mode == "shared":
        return resource.credential_id == pin.credential_id
    if pin.mode != "per_user":
        return False
    current = await db.scalar(
        select(ResourceCredentialBinding.credential_id)
        .filter_by(
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            user_id=subject,
            resource_type=pin.kind,
            resource_id=pin.resource_id,
        )
        .where(selected_binding(pin.profile_id))
        .with_for_update()
    )
    return current == pin.credential_id
