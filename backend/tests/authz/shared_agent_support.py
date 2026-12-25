"""Another member's agent shared to the test user, with one link of every kind."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from uuid import UUID

import pytest
from fastapi import FastAPI
from langchain_core.tools import StructuredTool
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import ToolApprovalPolicyV1
from app.approvals.attached import agent_skills
from app.approvals.tool_grants import runtime_name
from app.approvals.tool_modes import ToolApprovalPlan
from app.authz.agent_access import owner_context
from app.authz.service import AuthzService
from app.guardrails.tool_risk import DEFAULT_ACTIONS, ToolRiskPolicy
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.mcp_tool import AgentMcpToolLink
from app.models.skill import AgentSkillLink
from app.models.tool import AgentToolLink
from app.services.chat.run_agents import get_run_agent_with_tools
from app.services.chat.runtime_context import build_tools_config
from app.tools.keys import attach_tool_ref, ref_from_config, ref_of, skill_ref
from app.tools.risk import attach_tool_risk, execute_in_skill_risk, risk_from_tool_config
from tests.authz.d04_support import (
    OTHER_USER_ID,
    AuthzSwitch,
    add_server,
    add_tool,
    allow,
    grant_to_me,
)
from tests.authz.e01_support import add_agent, add_skill
from tests.conftest import TestSession

EDITOR = ("can_run", "can_view_config", "can_edit")
VIEWER = ("can_run", "can_view_config")
type Grants = tuple[tuple[str, str], ...]
RELAXED = ("external_mutation", "code_execution", "write_internal")
LINKS = {
    "tool_ids": (AgentToolLink.agent_id, AgentToolLink.tool_id, AgentToolLink),
    "mcp_tool_ids": (AgentMcpToolLink.agent_id, AgentMcpToolLink.mcp_tool_id, AgentMcpToolLink),
    "skill_ids": (AgentSkillLink.agent_id, AgentSkillLink.skill_id, AgentSkillLink),
    "sub_agent_ids": (
        AgentSubAgentLink.parent_agent_id,
        AgentSubAgentLink.sub_agent_id,
        AgentSubAgentLink,
    ),
}

type Access = Callable[..., AuthzService]


@dataclass
class SharedAgent:
    agent: Agent
    ids: dict[str, UUID]


def access(app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Access:
    """Serve requests and background decisions with the given ``(permission, object)`` pairs.
    ``delegated`` are the objects the agent itself may use, as a confirmed link grants;
    ``owner`` are the pairs the agent's owner holds."""
    switch = AuthzSwitch(app)

    def use(agent: Agent, *permissions: str, also: Grants = (), delegated=(), owner: Grants = ()):
        held = allow(*((one, f"agent:{agent.id}") for one in permissions), *also)
        held |= {(f"user:{agent.user_id}", *one) for one in owner}
        held |= {(f"agent:{agent.id}", "can_use", obj) for obj in delegated}
        service = switch.use(held)
        monkeypatch.setattr("app.authz.runtime._current", service)
        return service

    return use


async def linked_agent(
    db: AsyncSession, *, owner: UUID, links: UUID, required: bool = True
) -> SharedAgent:
    """``owner``'s agent with a tool, MCP tool, skill and subagent that ``links`` owns."""
    agent = await add_agent(db, owner=owner)
    tool = await add_tool(db, owner=links, name="private-tool")
    server, mcp = await add_server(db, owner=links, name="private-server")
    skill = await add_skill(db, owner=links, slug=f"private-skill-{agent.id.hex[:6]}")
    child = await add_agent(db, owner=links)
    child.name = "private-agent"
    ids = {
        "tool_ids": tool.id,
        "mcp_tool_ids": mcp.id,
        "skill_ids": skill.id,
        "sub_agent_ids": child.id,
        "server": server.id,
    }
    kept = {"delegated_by": owner, "required": required}
    db.add_all(
        [
            AgentToolLink(agent_id=agent.id, tool_id=tool.id, **kept),
            AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp.id, **kept),
            AgentSkillLink(agent_id=agent.id, skill_id=skill.id, **kept),
            AgentSubAgentLink(parent_agent_id=agent.id, sub_agent_id=child.id, **kept),
        ]
    )
    if owner == OTHER_USER_ID:
        await grant_to_me(db, "agent", agent.id)
    await db.commit()
    return SharedAgent(agent, ids)


async def run_decisions(agent_id: UUID, settings: ToolApprovalPolicyV1 | None) -> dict[str, str]:
    """What a run of the agent asks under ``settings`` (those its conversation holds), in a
    company that lets a tool's own default lift the ask."""
    company = ToolRiskPolicy(
        actions={**DEFAULT_ACTIONS, **dict.fromkeys(RELAXED, "approval_relaxable")}
    )
    plan = ToolApprovalPlan("chat", settings=settings, company=company)
    async with TestSession() as db:
        agent = await db.get_one(Agent, agent_id)
        owner = owner_context(agent)
        loaded = await get_run_agent_with_tools(db, agent_id, owner)
        assert loaded is not None
        found: dict[str, str] = {}
        for config in await build_tools_config(loaded, context=owner, db=db, read_only=True):
            tool = StructuredTool.from_function(print, name="probe", description="probe")
            attach_tool_ref(tool, ref_from_config(config, name=runtime_name(config)))
            attach_tool_risk(tool, risk_from_tool_config(config))
            found[ref_of(tool).key] = plan.decide(tool).kind
        whole = attach_tool_risk(
            StructuredTool.from_function(print, name="execute_in_skill", description="probe"),
            execute_in_skill_risk(),
        )
        for skill in agent_skills(loaded, loaded.skill_links):
            part = skill_ref(skill)
            found[part.key] = plan.decide_part(part, whole).kind
    return found


async def links_of(agent_id: UUID) -> dict[str, list[tuple[UUID, UUID | None, bool]]]:
    """``(target, delegator, required)`` of every link, read in a session of its own."""
    found: dict[str, list[tuple[UUID, UUID | None, bool]]] = {}
    async with TestSession() as db:
        for name, (parent, target, model) in LINKS.items():
            rows = await db.execute(
                select(target, model.delegated_by, model.required).where(parent == agent_id)
            )
            found[name] = sorted((row[0], row[1], row[2]) for row in rows)
    return found


def screen_request(body: dict, **changes: object) -> dict[str, object]:
    """What the settings page sends: every field of the answer it was given."""
    return {
        "name": body["name"],
        "description": body["description"] or "",
        "system_prompt": body["system_prompt"],
        "model_id": body["model"]["id"],
        "identity_mode": body["identity_mode"],
        "tool_ids": [row["id"] for row in body["tools"]],
        "mcp_tool_ids": [row["id"] for row in body["mcp_tools"]],
        "skill_ids": [row["id"] for row in body["skills"]],
        "sub_agent_ids": [row["id"] for row in body["sub_agents"]],
        "required_link_ids": body["required_link_ids"],
        "shown_link_ids": [
            row["id"]
            for name in ("tools", "mcp_tools", "skills", "sub_agents")
            for row in body[name]
        ],
        "middleware_configs": body["middleware_configs"],
        "model_params": {
            **(body["model_params"] or {}),
            "temperature": 0.7,
            "top_p": 1.0,
            "max_tokens": 4096,
        },
        "opener_questions": body["opener_questions"] or [],
        "model_fallback_ids": body["model_fallback_ids"],
        "runtime_policy": body["runtime_policy"],
        **changes,
    }
