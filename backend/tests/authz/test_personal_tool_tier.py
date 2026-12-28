from uuid import UUID

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models.organization import TenantMember
from app.tools.tiers import current_approval


async def test_personal_admin_can_preapprove_only_their_own_workspace(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant")
    monkeypatch.setattr(settings, "registration_policy", "personal_tenant")
    monkeypatch.setattr(settings, "allow_first_user_as_admin", False)
    key = "builtin:execute"

    async def register(name: str) -> UUID:
        registered = await raw_client.post(
            "/api/auth/register",
            json={"email": f"{name}@example.com", "password": "correct horse", "name": name},
        )
        assert registered.status_code == 201
        raw_client.headers["X-CSRF-Token"] = registered.json()["csrf_token"]
        user = UUID(registered.json()["user"]["id"])
        tenant = await db.scalar(select(TenantMember.tenant_id).where(TenantMember.user_id == user))
        assert tenant is not None
        return tenant

    first = await register("solo")
    url = f"/api/tenants/{first}/guardrails/tool-policies"
    targets = await raw_client.get(f"{url}/targets")
    assert targets.status_code == 200
    review = next(target for target in targets.json() if target["key"] == key)
    assert review["effective_tier"] == 3
    response = await raw_client.put(
        f"{url}/{key}",
        headers={"If-Match": (await raw_client.get(url)).headers["etag"]},
        json={"preapprove_tier3": True, "tool_fingerprint": review["tool_fingerprint"]},
    )
    assert response.status_code == 200, response.text
    assert response.json()["policy"]["preapprove_tier3"]

    raw_client.cookies.clear()
    del raw_client.headers["X-CSRF-Token"]
    second = await register("another")
    assert second != first
    first_policy = await current_approval(db, first, key)
    second_policy = await current_approval(db, second, key)
    assert first_policy and not first_policy.requires_approval
    assert second_policy and second_policy.requires_approval
    second_list = await raw_client.get(f"/api/tenants/{second}/guardrails/tool-policies")
    assert second_list.status_code == 200
    assert not second_list.json()["policies"]


async def test_tier_writes_require_the_signed_in_administrators_csrf_header(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.mcp_server import McpServer
    from app.models.mcp_tool import McpTool
    from app.models.organization import Organization
    from app.models.tool import Tool

    monkeypatch.setattr(settings, "deployment_mode", "multi_tenant")
    monkeypatch.setattr(settings, "registration_policy", "personal_tenant")
    monkeypatch.setattr(settings, "allow_first_user_as_admin", False)
    registered = await raw_client.post(
        "/api/auth/register",
        json={"email": "owner@example.com", "password": "correct horse", "name": "Owner"},
    )
    assert registered.status_code == 201
    owner = UUID(registered.json()["user"]["id"])
    tenant = await db.scalar(select(TenantMember.tenant_id).where(TenantMember.user_id == owner))
    assert tenant is not None
    org = await db.scalar(select(Organization.id).where(Organization.tenant_id == tenant))
    assert org is not None
    scope = {"user_id": owner, "org_id": org, "tenant_id": tenant}
    tool = Tool(**scope, name="calendar", definition_key="http_request", parameters={})
    server = McpServer(
        **scope, name="events", transport="streamable_http", url="https://mcp.example.test"
    )
    db.add_all([tool, server])
    await db.flush()
    mcp = McpTool(server_id=server.id, name="sync", input_schema={})
    db.add(mcp)
    await db.commit()
    company = f"/api/tenants/{tenant}/guardrails"
    tag = (await raw_client.get(f"{company}/tool-policies")).headers["etag"]
    for path in (
        f"/api/tools/{tool.id}/risk-tier",
        f"/api/mcp-servers/{server.id}/tools/{mcp.id}/risk-tier",
        f"{company}/tool-tiers/tool:{tool.id}",
    ):
        result = await raw_client.put(path, headers={"If-Match": tag}, json={"risk_tier": 3})
        assert result.status_code == 403, result.text
        assert result.json()["error"]["code"] == "csrf_mismatch"
    assert (await raw_client.get(f"{company}/tool-policies")).headers["etag"] == tag
    await db.refresh(tool)
    await db.refresh(mcp)
    assert tool.risk_tier is None and mcp.risk_tier is None
