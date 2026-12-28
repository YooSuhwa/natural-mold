"""Only a company administrator lowers a tool's tier. An edit keeps the one in force.

A new server address is not such an edit: the operator's list of trusted servers decides what
its tools may do, as it does for a server registered there for the first time.
"""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import Select

from app.mcp import review
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.tool import Tool
from app.tools.tiers import TierInfo, mcp_tier


def held[T: Tool | McpTool](rows: Select[tuple[T]]) -> Select[tuple[T]]:
    """The rows as they are now, held until the change commits.

    Of two changes at once, the later one has to see what the first one changed. Otherwise each
    would judge the tier by what the other has just replaced. An agent can still take the tool
    in the meantime, which only needs its id.
    """
    return rows.with_for_update(key_share=True).execution_options(populate_existing=True)


def keep_tier(tool: Tool | McpTool, before: TierInfo, after: TierInfo) -> int | None:
    """Store and return the tier the tool had when its new name or definition would lower it.

    Returning to the exact definition an administrator lowered applies that decision again.
    """
    decided = tool.risk_tier is not None and tool.risk_tier_fingerprint == after.tool_fingerprint
    if after.effective_tier >= before.effective_tier or decided:
        return None
    tool.risk_tier, tool.risk_tier_fingerprint = before.effective_tier, None
    return tool.risk_tier


def decide_definition(
    tool: McpTool,
    server: McpServer,
    decision: review.Decision,
    *,
    reviewer_id: UUID,
    expected_fingerprint: str | None,
) -> str:
    """``review.decide`` for a manager, who may approve a definition but not its lower tier."""
    before = mcp_tier(tool, server)
    applied = review.decide(
        tool,
        decision,
        reviewer_id=reviewer_id,
        server_url=server.url,
        expected_fingerprint=expected_fingerprint,
    )
    if not server.is_system:
        keep_tier(tool, before, mcp_tier(tool, server))
    return applied
