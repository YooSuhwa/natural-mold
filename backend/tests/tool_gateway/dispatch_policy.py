"""A live company approval for tests that exercise a registered transport without a chat."""

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import McpServer, McpTool, ResourcePolicy, Tool
from app.tools.tiers import mcp_tier, tool_tier


async def allow_registered_call(db: AsyncSession, tool: Tool | McpTool) -> None:
    await db.flush()
    if isinstance(tool, McpTool):
        server = await db.get_one(McpServer, tool.server_id)
        tier = mcp_tier(tool, server)
        key, tenant = f"mcp:{tool.id}", server.tenant_id
    else:
        tier = tool_tier(tool)
        key, tenant = f"tool:{tool.id}", tool.tenant_id
    assert tenant
    policy = await db.scalar(
        select(ResourcePolicy).filter_by(tenant_id=tenant, resource_key=key, org_id=None)
    )
    if policy is None:
        policy = ResourcePolicy(tenant_id=tenant, resource_key=key)
        db.add(policy)
    policy.allowed_modes = ["never"]
    policy.default_mode = "never"
    policy.preapprove_tier3 = tier.effective_tier == 3
    policy.preapproved_fingerprint = tier.tool_fingerprint if policy.preapprove_tier3 else None
    await db.commit()
