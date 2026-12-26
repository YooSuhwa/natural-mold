"""One locked edit contract for tenant administrators and resource editors."""

from __future__ import annotations

from dataclasses import asdict
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.audit_actions import RESOURCE_POLICY_UPDATED, TOOL_RISK_TIER_UPDATED
from app.exceptions import ConflictError, ForbiddenError, NotFoundError, ValidationError
from app.guardrails.policy import row_policy
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.organization import Tenant
from app.models.resource_policy import ResourcePolicy
from app.models.tool import Tool
from app.schemas.guardrails import ToolTierOut, ToolTierUpdate
from app.services.guardrails_admin import CompanyMutation, _audit, _company_admin
from app.services.tenants.versioning import bump_timestamp, etag, require_current_version
from app.tenancy.admin_context import TenantAdminContext
from app.tools.tiers import TierInfo, mcp_tier, tool_tier, visible


def require_fingerprint(expected: str | None, actual: str | None) -> None:
    if not actual or expected != actual:
        raise ConflictError("stale_tool_fingerprint", "도구가 변경되었습니다. 다시 확인해 주세요.")


async def _locked(
    db: AsyncSession, tenant_id: UUID, key: str, *, server_id: UUID | None = None
) -> tuple[Tool | McpTool, TierInfo]:
    kind, _, item = key.partition(":")
    invalid = ValidationError("TOOL_TIER_INVALID", "이 도구의 위험 등급은 바꿀 수 없습니다.")
    missing = NotFoundError("TOOL_POLICY_TARGET_NOT_FOUND", "도구를 찾을 수 없습니다.")
    if kind not in ("tool", "mcp"):
        raise invalid
    try:
        identifier = UUID(item)
    except ValueError:
        raise missing from None
    if key != f"{kind}:{identifier}":
        raise missing
    if kind == "tool":
        row = await db.scalar(
            select(Tool)
            .where(Tool.id == identifier, visible(Tool, tenant_id))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if row is None:
            raise missing
        if row.is_system or row.tenant_id != tenant_id or row.definition_key.startswith("builtin:"):
            raise invalid
        return row, tool_tier(row)
    pair = (
        await db.execute(
            select(McpTool, McpServer)
            .join(McpServer, McpServer.id == McpTool.server_id)
            .where(McpTool.id == identifier, visible(McpServer, tenant_id))
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    if pair is None:
        raise missing
    tool, server = pair
    if server_id is not None and server.id != server_id:
        raise missing
    if server.is_system or server.tenant_id != tenant_id:
        raise invalid
    return tool, mcp_tier(tool, server)


async def current_etag(db: AsyncSession, tenant_id: UUID) -> str:
    timestamp = await db.scalar(select(Tenant.updated_at).where(Tenant.id == tenant_id))
    if timestamp is None:
        raise NotFoundError("not_found", "회사를 찾을 수 없습니다.")
    return etag(timestamp)


async def for_company(
    mutation: CompanyMutation, context: TenantAdminContext, key: str, payload: ToolTierUpdate
) -> tuple[ToolTierOut, str]:
    tenant = await _company_admin(mutation, context)
    return await _change(mutation, tenant, key, payload, admin=True)


async def for_manager(
    mutation: CompanyMutation,
    tenant_id: UUID,
    key: str,
    payload: ToolTierUpdate,
    *,
    server_id: UUID | None = None,
) -> tuple[ToolTierOut, str]:
    tenant = await mutation.db.scalar(
        select(Tenant)
        .where(Tenant.id == tenant_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if tenant is None:
        raise NotFoundError("not_found", "회사를 찾을 수 없습니다.")
    return await _change(mutation, tenant, key, payload, admin=False, server_id=server_id)


async def _revoke_preapproval(mutation: CompanyMutation, tenant_id: UUID, key: str) -> None:
    row = await mutation.db.scalar(
        select(ResourcePolicy)
        .where(
            ResourcePolicy.tenant_id == tenant_id,
            ResourcePolicy.org_id.is_(None),
            ResourcePolicy.resource_key == key,
            ResourcePolicy.preapprove_tier3.is_(True),
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if row is None:
        return
    before = {
        **row_policy(row).to_json(),
        "preapprove_tier3": True,
        "preapproved_fingerprint": row.preapproved_fingerprint,
    }
    row.preapprove_tier3 = False
    row.preapproved_fingerprint = None
    row.updated_by = mutation.actor.id
    if row_policy(row).is_empty:
        await mutation.db.delete(row)
    await _audit(
        mutation.db,
        mutation.request,
        mutation.actor,
        tenant_id,
        RESOURCE_POLICY_UPDATED,
        ("resource_policy", key, row.resource_name),
        before,
        {**before, "preapprove_tier3": False, "preapproved_fingerprint": None},
    )


async def _change(
    mutation: CompanyMutation,
    tenant: Tenant,
    key: str,
    payload: ToolTierUpdate,
    *,
    admin: bool,
    server_id: UUID | None = None,
) -> tuple[ToolTierOut, str]:
    db = mutation.db
    require_current_version(tenant.updated_at, mutation.expected_version)
    row, before = await _locked(db, tenant.id, key, server_id=server_id)
    stored = payload.risk_tier
    requested = stored if stored is not None else before.base_tier
    if not admin and requested < before.effective_tier:
        raise ForbiddenError("TOOL_TIER_FORBIDDEN", "회사 관리자만 위험 등급을 낮출 수 있습니다.")
    if requested < before.base_tier or payload.tool_fingerprint is not None:
        require_fingerprint(payload.tool_fingerprint, before.tool_fingerprint)
    after = TierInfo(before.base_tier, stored, requested, before.tool_fingerprint)
    if before != after:
        row.risk_tier = stored
        row.risk_tier_fingerprint = (
            before.tool_fingerprint if requested < before.base_tier else None
        )
        if before.effective_tier == 3 and requested < 3:
            await _revoke_preapproval(mutation, tenant.id, key)
        await _audit(
            db,
            mutation.request,
            mutation.actor,
            tenant.id,
            TOOL_RISK_TIER_UPDATED,
            ("mcp_tool" if server_id or isinstance(row, McpTool) else "tool", key, row.name),
            asdict(before),
            asdict(after),
        )
    tenant.updated_at = bump_timestamp(tenant.updated_at)
    version = etag(tenant.updated_at)
    await db.commit()
    return ToolTierOut(resource_key=key, **asdict(after)), version
