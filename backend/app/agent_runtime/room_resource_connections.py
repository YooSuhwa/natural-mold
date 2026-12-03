"""Reauthorize the connections captured by a room actor without opening their secrets."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_skill_connections import RoomSkillConnection, recheck_skill_connections
from app.authz.conversation_agent_checks import current_authz
from app.authz.org_context import OrgContext
from app.authz.room_access import room_not_found
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.authz.tool_blocks import blocked_tool_ids
from app.credentials.boundary import ResolvedCredential
from app.credentials.company_use import designated_to, is_company_credential
from app.credentials.run_resolution import RunCredentialResolver
from app.mcp import review
from app.models.mcp_server import McpServer
from app.models.tool import Tool


@dataclass(frozen=True, slots=True)
class RoomToolConnection:
    resource_id: UUID
    credential_id: UUID | None
    mcp_tool_id: UUID | None = None
    credential_mode: str = "none"
    revision: str | None = None
    allowed_hosts: tuple[str, ...] = ()
    registration_fingerprint: str | None = None
    approved_fingerprint: str | None = None
    clock_policy_digest: str | None = None
    news_policy_digest: str | None = None

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> RoomToolConnection:
        from app.agent_runtime.room_clock_approval import is_room_clock_config
        from app.agent_runtime.room_news_connection import is_room_news_config

        mcp_tool_id = config.get("mcp_tool_id")
        resource_id = config["mcp_server_id"] if mcp_tool_id else config["tool_id"]
        credential_id = config.get("credential_id")
        return cls(
            resource_id=UUID(str(resource_id)),
            credential_id=UUID(str(credential_id)) if credential_id else None,
            mcp_tool_id=UUID(str(mcp_tool_id)) if mcp_tool_id else None,
            credential_mode=config["room_credential_mode"],
            revision=config.get("room_credential_revision"),
            allowed_hosts=tuple(
                sorted((config.get("credential_destination") or {}).get("allowed_hosts", ()))
            ),
            registration_fingerprint=config.get("room_registration_fingerprint"),
            approved_fingerprint=config.get("mcp_reviewed_fingerprint"),
            clock_policy_digest=config["room_clock_policy_digest"]
            if is_room_clock_config(config)
            else None,
            news_policy_digest=config["room_news_policy_digest"]
            if is_room_news_config(config)
            else None,
        )


def room_connection_fields(
    context: OrgContext, resource: Tool | McpServer, resolved: ResolvedCredential | None
) -> dict[str, str | None]:
    if not isinstance(context, RoomExecutionContext):
        return {}
    return {
        "room_credential_mode": resource.credential_mode,
        "room_credential_revision": resolved.revision if resolved else None,
        "room_registration_fingerprint": (
            resource.registration_fingerprint if isinstance(resource, McpServer) else None
        ),
    }


async def _require_connection(
    db: AsyncSession,
    resolver: RunCredentialResolver,
    resource: Tool | McpServer,
    expected: RoomToolConnection,
) -> None:
    if (
        resource.registration_state != "approved"
        or resource.credential_mode != expected.credential_mode
    ):
        raise room_not_found()
    kind = "mcp_server" if expected.mcp_tool_id else "tool"
    await resolver.require_resource(resource, kind, room_not_found())
    credential = await resolver.credential_for(resource, kind, metadata_only=True)
    if credential is None:
        if expected.credential_id is not None or resource.credential_mode == "per_user":
            raise room_not_found()
        return
    if (
        credential.id != expected.credential_id
        or credential.status != "active"
        or credential.updated_at.isoformat() != expected.revision
        or tuple(sorted(credential.allowed_hosts or ())) != expected.allowed_hosts
    ):
        raise room_not_found()
    context = resolver.subject.context
    if is_company_credential(credential, context.tenant_id) and not await designated_to(
        db, credential, context.org_id
    ):
        raise room_not_found()


async def recheck_resource_connections(
    db: AsyncSession,
    plan: RuntimeAccessPlan,
    connections: tuple[RoomToolConnection, ...],
    skill_ids: tuple[UUID, ...],
    skill_connections: tuple[RoomSkillConnection, ...],
) -> None:
    """Use the fresh actor plan. Any withdrawn link invalidates its captured handle."""
    tools = {link.tool_id: link.tool for link in plan.tool_links if link.link_status == "active"}
    mcp = {
        link.mcp_tool_id: link.mcp_tool
        for link in plan.mcp_tool_links
        if link.link_status == "active"
    }
    ctx = plan.subject.context
    blocked = await blocked_tool_ids(
        db,
        ctx.org_id,
        ctx.user_id,
        [entry.mcp_tool_id for entry in connections if entry.mcp_tool_id],
    )
    resolver = RunCredentialResolver(db, plan.subject, current_authz(), decided=plan.decided)
    for entry in connections:
        if entry.mcp_tool_id is None:
            tool = tools.get(entry.resource_id)
            if tool is None or not tool.enabled:
                raise room_not_found()
            if entry.news_policy_digest is not None:
                from app.agent_runtime.room_news_access import (
                    RoomNewsSelection,
                    require_room_news_selection,
                )

                if not isinstance(ctx, RoomExecutionContext) or entry.credential_id is None:
                    raise room_not_found()
                # The native guard needs the original, expired binding to present its card.
                # Only the reviewed tool can open it, after a separate active-credential check.
                await require_room_news_selection(
                    db, ctx, RoomNewsSelection(entry.resource_id, entry.credential_id), plan=plan
                )
                continue
            if entry.clock_policy_digest is not None:
                from app.agent_runtime.room_clock_approval import (
                    clock_approval_configured,
                    is_clock_resource,
                )

                if not is_clock_resource(tool, ctx) or not clock_approval_configured(
                    plan.agent.middleware_configs
                ):
                    raise room_not_found()
            await _require_connection(db, resolver, tool, entry)
        else:
            item = mcp.get(entry.mcp_tool_id)
            if (
                item is None
                or item.id in blocked
                or not review.is_usable(item)
                or item.server is None
                or item.server_id != entry.resource_id
                or item.approved_fingerprint != entry.approved_fingerprint
                or item.server.status == "disabled"
                or item.server.registration_fingerprint != entry.registration_fingerprint
            ):
                raise room_not_found()
            await _require_connection(db, resolver, item.server, entry)

    await recheck_skill_connections(db, plan, skill_ids, skill_connections)
