"""Credential-binding validation / requirement helpers for the
marketplace install flow — BE-S3 split of ``install_service``. Function
bodies are moved verbatim; only import plumbing changed.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_delegations import sync_agent_delegations
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scoped
from app.error_codes import marketplace_credential_required, marketplace_invalid_package
from app.marketplace import credential_requirements
from app.marketplace.install.common import _now
from app.marketplace.runtime_policy import canonicalize_agent_blueprint_runtime_policy
from app.mcp import review
from app.mcp.limits import ToolsTooLarge, check, check_size
from app.models.credential import Credential
from app.models.marketplace import MarketplaceVersion, SkillCredentialBinding
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.skill import Skill
from app.tools.tier_hold import held, keep_tier
from app.tools.tiers import mcp_tier


async def _persist_bindings(
    db: AsyncSession,
    *,
    skill: Skill,
    context: OrgContext,
    bindings: dict[str, uuid.UUID],
) -> list[SkillCredentialBinding]:
    """Validate and create binding rows. Each binding goes through the
    same validator as the standalone PUT endpoint (Spec §10.6)."""

    rows: list[SkillCredentialBinding] = []
    for key, credential_id in bindings.items():
        row = await credential_requirements.upsert_binding(
            db,
            skill=skill,
            context=context,
            requirement_key=key,
            credential_id=credential_id,
        )
        rows.append(row)
    return rows


def _mcp_required_keys(version: MarketplaceVersion) -> list[str]:
    requirements = version.credential_requirements or []
    keys: list[str] = []
    for requirement in requirements:
        if isinstance(requirement, dict) and requirement.get("required"):
            key = requirement.get("key")
            if isinstance(key, str) and key:
                keys.append(key)
    return keys


def _credential_requirements_by_key(
    version: MarketplaceVersion,
) -> dict[str, dict[str, Any]]:
    return {
        str(req.get("key")): req
        for req in (version.credential_requirements or [])
        if isinstance(req, dict) and req.get("key")
    }


def _required_credential_keys(version: MarketplaceVersion) -> list[str]:
    return [
        key
        for key, requirement in _credential_requirements_by_key(version).items()
        if requirement.get("required")
    ]


def _agent_blueprint_payload_with_requirements(
    version: MarketplaceVersion,
) -> dict[str, Any]:
    payload = dict(version.payload or {})
    if version.credential_requirements:
        raw_setup = payload.get("setup")
        setup = raw_setup if isinstance(raw_setup, dict) else {}
        payload["setup"] = {
            **setup,
            "required_credentials": list(version.credential_requirements or []),
        }
    return canonicalize_agent_blueprint_runtime_policy(payload)


async def _validate_version_credential_bindings(
    db: AsyncSession,
    *,
    version: MarketplaceVersion,
    context: OrgContext,
    bindings: dict[str, uuid.UUID],
) -> dict[str, str]:
    requirement_by_key = _credential_requirements_by_key(version)
    normalized: dict[str, str] = {}
    for key, credential_id in bindings.items():
        requirement = requirement_by_key.get(key)
        if requirement is None:
            raise marketplace_credential_required(f"unknown credential binding: {key}")

        credential = await db.scalar(
            private_scoped(
                select(Credential).where(
                    Credential.id == credential_id,
                    Credential.status == "active",
                    Credential.is_system.is_(False),
                ),
                Credential,
                context,
            )
        )
        if credential is None:
            raise marketplace_credential_required(f"invalid credential binding: {key}")

        expected_definition = requirement.get("definition_key")
        if expected_definition and credential.definition_key != expected_definition:
            raise marketplace_credential_required(f"credential definition mismatch: {key}")
        normalized[key] = str(credential.id)
    return normalized


async def _validate_mcp_bindings(
    db: AsyncSession,
    *,
    version: MarketplaceVersion,
    context: OrgContext,
    bindings: dict[str, uuid.UUID],
) -> uuid.UUID | None:
    requirements = version.credential_requirements or []
    requirement_by_key = {
        str(req.get("key")): req for req in requirements if isinstance(req, dict) and req.get("key")
    }
    credential_id = bindings.get("mcp_auth")
    if credential_id is None:
        return None

    requirement = requirement_by_key.get("mcp_auth")
    credential = await db.scalar(
        private_scoped(
            select(Credential).where(
                Credential.id == credential_id,
                Credential.status == "active",
                Credential.is_system.is_(False),
            ),
            Credential,
            context,
        )
    )
    if credential is None:
        raise marketplace_credential_required("MCP credential binding is invalid")
    expected_definition = (
        requirement.get("definition_key") if isinstance(requirement, dict) else None
    )
    if expected_definition and credential.definition_key != expected_definition:
        raise marketplace_credential_required("MCP credential definition mismatch")
    return credential.id


def _apply_mcp_payload_to_server(
    *,
    server: McpServer,
    payload: dict[str, Any],
    name: str,
    credential_id: uuid.UUID | None,
) -> None:
    server.name = name
    server.description = payload.get("description")
    server.transport = str(payload.get("transport") or "streamable_http")
    server.url = payload.get("url")
    server.command = payload.get("command")
    server.args = list(payload.get("args") or [])
    server.env_vars = dict(payload.get("env_vars") or {})
    server.headers = dict(payload.get("headers") or {})
    server.credential_id = credential_id
    if "call_timeout_seconds" in payload:
        server.call_timeout_seconds = payload["call_timeout_seconds"]
    server.status = "unknown"
    server.last_error = None


@contextmanager
def _within_limits() -> Iterator[None]:
    try:
        yield
    except ToolsTooLarge:
        raise marketplace_invalid_package(
            "MCP 서버의 도구가 너무 많거나 설명이 너무 길어서 설치할 수 없습니다."
        ) from None


def _check_snapshot(snapshot: list[Any]) -> None:
    rows = (row for row in snapshot if isinstance(row, dict))
    with _within_limits():
        check_size(
            (str(row.get("name") or ""), row.get("description"), [row.get("input_schema")])
            for row in rows
        )


async def _materialize_mcp_tool_snapshot(
    db: AsyncSession,
    *,
    server: McpServer,
    payload: dict[str, Any],
    preserve_enabled: bool = False,
    context: OrgContext | None = None,
) -> None:
    """Materialize publisher-provided ``tool_snapshot`` rows as ``McpTool``.

    F-02: with ``context``, agents that lose their last linked tool of this server lose
    its delegation grant too (revoke only; the remaining links were not made by the actor).

    ``install_defaults.enabled_tool_names`` (written by the publish flow in
    ``mcp_server.build_mcp_server_payload``) selects which snapshot tools
    start enabled; tools outside the list are created/updated disabled.
    When the list is absent the legacy behavior (everything enabled) holds.

    ``preserve_enabled=True`` keeps the existing ``enabled`` flag on tools the
    user may have toggled manually — used by credential-only refreshes
    (``reuse_or_update``) where re-applying publish defaults would be
    surprising. New tools and snapshot pruning still follow the defaults.

    A tool the package no longer lists is deleted, unless a manager has yet to approve a version
    of it or refused one. That one stays, out of reach of agents, and its review goes on when
    the package lists it again.

    Known limitation (design §6.1): snapshot tools trust the publisher's
    ``name``/``description``/``input_schema`` verbatim — until a real MCP
    discovery run validates the server, phantom tools (entries the server
    never actually exposes) are possible. We intentionally do NOT run a
    network discovery here so installs stay deterministic and offline-safe;
    the scheduler/health-poll discovery path reconciles the truth later. From then on the
    server and its managers settle a tool's definition, so applying a package again leaves it
    (and a version waiting for review) as it is.
    """

    raw_snapshot = payload.get("tool_snapshot")
    snapshot_present = isinstance(raw_snapshot, list)
    snapshot = raw_snapshot if snapshot_present else []
    _check_snapshot(snapshot)
    raw_install_defaults = payload.get("install_defaults")
    install_defaults = raw_install_defaults if isinstance(raw_install_defaults, dict) else {}
    raw_enabled_names = install_defaults.get("enabled_tool_names")
    enabled_names: set[str] | None = (
        {str(name) for name in raw_enabled_names} if isinstance(raw_enabled_names, list) else None
    )
    stored = select(McpTool).where(McpTool.server_id == server.id)
    existing_tools = (await db.scalars(stored)).all() if snapshot_present else []
    before = review.taken(existing_tools)
    kept: dict[str, McpTool] = {}
    for row in snapshot:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "").strip()
        if not name:
            continue
        enabled = name in enabled_names if enabled_names is not None else True
        input_schema = row.get("input_schema") if isinstance(row.get("input_schema"), dict) else {}
        found = select(McpTool).where(McpTool.server_id == server.id, McpTool.name == name)
        tool = await db.scalar(held(found.limit(1)))
        if tool is None:
            tool = McpTool(
                id=uuid.uuid4(),
                server_id=server.id,
                name=name,
                description=row.get("description"),
                input_schema=input_schema,
                enabled=enabled,
                last_seen_at=_now(),
            )
            db.add(tool)
        else:
            if not review.checked(tool):
                tier = mcp_tier(tool, server)
                tool.description = row.get("description")
                tool.input_schema = input_schema
                keep_tier(tool, tier, mcp_tier(tool, server))
            if not preserve_enabled:
                tool.enabled = enabled
            tool.last_seen_at = _now()
        kept[name] = tool
    dropped = [tool for tool in existing_tools if tool.name not in kept]
    with _within_limits():
        check(review.taken([*kept.values(), *filter(review.has_unapproved, dropped)]), before)

    if snapshot_present:
        unlinked: set[uuid.UUID] = set()
        for tool in dropped:
            linked = select(AgentMcpToolLink.agent_id).where(
                AgentMcpToolLink.mcp_tool_id == tool.id
            )
            unlinked |= set(await db.scalars(linked))
            await db.execute(
                delete(AgentMcpToolLink).where(AgentMcpToolLink.mcp_tool_id == tool.id)
            )
            if not review.has_unapproved(tool):
                await db.delete(tool)
            elif tool.review_state == "approved":
                tool.enabled = False
        for agent_id in sorted(unlinked, key=lambda item: item.bytes):
            if context is not None:
                await sync_agent_delegations(db, context, agent_id)
        server.last_tool_count = len(kept)
