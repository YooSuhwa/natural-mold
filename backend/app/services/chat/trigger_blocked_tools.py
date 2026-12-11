"""Trigger-unsafe capabilities of a run's tree (plan 11.6; F-06 plan-aware split).

Moved from ``runtime_context``. With the run's ``RuntimeAccessPlan`` only the links the
plan allows are probed (a denied optional capability is excluded, not a failure); each
child is planned as a decided link (``root=False``) of the fixed trigger run. A tool the
company blocks by its risk level (guardrails/tool_risk.py) is not run, so it does not count.
"""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING, Any

from app.authz.runtime_access_planner import (
    RuntimeAccessPlan,
    RuntimeAccessPlanner,
    child_link_required,
)
from app.authz.runtime_capability_scope import require_runtime_capability_tree
from app.guardrails.policy import resolve_tool_risk
from app.guardrails.tool_risk import ToolRiskPolicy, config_blocked
from app.tools.risk import ToolRiskLevel, trigger_blocked_tools

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.authz.org_context import OrgContext
    from app.models.agent import Agent


async def trigger_blocked_tools_for_agent_tree(
    agent: Agent,
    *,
    db: AsyncSession,
    context: OrgContext,
    plan: RuntimeAccessPlan | None = None,
) -> list[Any]:
    """Return trigger-unsafe capabilities for parent plus one-hop children."""
    from app.services.chat.runtime_context import build_agent_skills

    if plan is None:
        require_runtime_capability_tree(agent, context)
    links = plan.sub_agent_links if plan is not None else agent.sub_agent_links
    policy = await resolve_tool_risk(db, context.tenant_id, agent.runtime_profile)
    blocked = _unsafe(
        policy,
        await _judged_tools(agent, context=context, db=db, plan=plan),
        has_agent_skills=bool(build_agent_skills(agent, context, plan)),
    )
    planner = RuntimeAccessPlanner(context, None)
    for link in links:
        child = link.sub_agent
        if child is None:
            continue
        child_plan = await planner.plan(child, root=False) if plan is not None else None
        if child_plan is not None and not child_link_required(plan, link):
            # As readiness and the run: an optional subagent's links are optional too.
            child_plan = replace(child_plan, parent_required=False)
        child_tools_config = await _judged_tools(child, context=context, db=db, plan=child_plan)
        blocked.extend(
            _unsafe(
                policy,
                child_tools_config,
                has_agent_skills=bool(build_agent_skills(child, context, child_plan)),
            )
        )
    return blocked


async def _judged_tools(
    agent: Agent, *, context: OrgContext, db: AsyncSession, plan: RuntimeAccessPlan | None
) -> list[Any]:
    """The tools to judge: the run's build (a required link's missing connection still
    blocks here), or, once an optional link was left out for its connection, every linked
    tool. Whether a tool is safe must not depend on its connection at this moment: the
    children are built again later and may have it by then.

    The root's plan already says what its bound build left out (its required links
    passed): it goes straight to the listing, so a refused refresh is not tried again."""
    from app.services.chat.runtime_context import build_tools_config

    if plan is None or not plan.connection_skipped:
        skipped: list[dict[str, Any]] = []
        tools = await build_tools_config(
            agent, context=context, db=db, conversation_id=None, plan=plan, skipped=skipped
        )
        if not skipped:
            return tools
    return await build_tools_config(
        agent, context=context, db=db, conversation_id=None, plan=plan, read_only=True
    )


def _unsafe(
    policy: ToolRiskPolicy | None, tools_config: list[Any], *, has_agent_skills: bool
) -> list[Any]:
    skills_blocked = policy is not None and policy.action(ToolRiskLevel.CODE_EXECUTION) == "block"
    return trigger_blocked_tools(
        [config for config in tools_config if not config_blocked(policy, config)],
        has_agent_skills=has_agent_skills and not skills_blocked,
    )


__all__ = ["trigger_blocked_tools_for_agent_tree"]
