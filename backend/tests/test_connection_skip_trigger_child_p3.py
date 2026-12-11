"""Tool connection card, step 1-1, trigger claim: a subagent's links are as required as the
parent's subagent link (as readiness says). Through an OPTIONAL subagent link, the child's
per-user tool with no connection does not block the scheduled run at claim; through a
required subagent link it does (``credential_binding_required`` -> ``auth_required``).

Drives ``claim_trigger_run`` (row lock, ``prepare_authorized_runtime(path="trigger")`` and
the trigger blocked-tools check) with real tool resolution; nothing is stubbed.
"""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.trigger_execution_claim import TriggerClaim, claim_trigger_run
from app.config import settings
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.tool import AgentToolLink, Tool
from tests.authz.d04_support import add_server, add_tool
from tests.authz.e01_support import add_agent, seed
from tests.authz.f05_support import CALLER, bind
from tests.authz.g01_support import enforce, runnable
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID

ME = f"user:{CALLER}"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


async def _trigger_tree(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, *, subagent_required: bool
) -> tuple[AgentTrigger, Agent, Agent, Tool]:
    """A trigger agent linking a subagent; the child declares a per-user tool required
    and has no binding for it. Every permission the run needs is granted."""
    agent = await add_agent(db, owner=CALLER)
    child = await add_agent(db, owner=CALLER)
    tool = await add_tool(db, owner=CALLER)
    tool.credential_mode, tool.credential_definition_key = "per_user", "http_bearer"
    db.add(AgentToolLink(agent_id=child.id, tool_id=tool.id, required=True))
    db.add(
        AgentSubAgentLink(
            parent_agent_id=agent.id, sub_agent_id=child.id, required=subagent_required
        )
    )
    trigger = AgentTrigger(
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        agent_id=agent.id,
        user_id=CALLER,
        trigger_type="interval",
        schedule_config={"interval_minutes": 10},
        input_message="go",
        status="active",
        run_count=0,
    )
    db.add(trigger)
    await db.commit()
    # The owner owns the whole tree; the child's model is the only extra grant.
    enforce(
        monkeypatch,
        *runnable(agent, account=CALLER),
        (ME, "can_use", f"llm_model:{child.model_id}"),
    )
    return trigger, agent, child, tool


async def _claim(db: AsyncSession, trigger: AgentTrigger) -> Any:
    return await claim_trigger_run(db, str(trigger.id), trigger.id, force=True)


async def test_an_optional_subagents_unconnected_tool_does_not_block_the_trigger(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    trigger, _agent, child, tool = await _trigger_tree(db, monkeypatch, subagent_required=False)

    claim = await _claim(db, trigger)

    # The run is claimed (started), not recorded as a blocked run.
    assert isinstance(claim, TriggerClaim), claim
    # The tool stays in the trigger-safety judgement (it makes the run ask for approval):
    # whether a tool is safe must not depend on its connection at claim, since the child
    # is built again later and may have the connection by then.
    assert [blocked.name for blocked in claim.blocked_tools] == [tool.name]
    assert claim.run.status == "queued" and claim.run.reason_code is None
    # The optional subagent is still part of the run.
    assert claim.access_plan is not None
    assert [link.sub_agent_id for link in claim.access_plan.sub_agent_links] == [child.id]
    runs = list(
        await db.scalars(select(AgentTriggerRun).where(AgentTriggerRun.trigger_id == trigger.id))
    )
    assert [run.id for run in runs] == [claim.run.id]


async def test_a_required_subagents_unconnected_tool_blocks_the_trigger(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    trigger, *_ = await _trigger_tree(db, monkeypatch, subagent_required=True)

    blocked = await _claim(db, trigger)

    # The claim records a blocked run: the owner must connect the child's tool first.
    assert isinstance(blocked, AgentTriggerRun), blocked
    assert (blocked.status, blocked.reason_code) == ("failed", "auth_required")
    # The stored machine code says why: the child's tool has no connection.
    assert blocked.error_message == "auth_required: credential_binding_required"


async def _unconnected_mcp(db: AsyncSession, agent: Agent) -> McpTool:
    """An optional per-user MCP tool of the owner's with no binding (MCP tools are not
    trigger-safe)."""
    server, mcp_tool = await add_server(db, owner=CALLER)
    server.credential_mode, server.credential_definition_key = "per_user", "http_bearer"
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id))
    await db.commit()
    return mcp_tool


async def test_a_roots_unconnected_optional_unsafe_tool_still_counts_for_the_trigger_check(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    trigger, agent, _child, tool = await _trigger_tree(db, monkeypatch, subagent_required=False)
    mcp_tool = await _unconnected_mcp(db, agent)

    claim = await _claim(db, trigger)

    assert isinstance(claim, TriggerClaim), claim
    assert [blocked.name for blocked in claim.blocked_tools] == [mcp_tool.name, tool.name]
    # The run itself still starts without the root's unconnected optional MCP tool.
    assert all(config.get("mcp_tool_id") != str(mcp_tool.id) for config in claim.tools_config)


async def test_a_refused_refresh_is_tried_once_per_trigger_claim(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The root's optional MCP whose refresh is refused: the claim's safety check lists it
    from the bound plan instead of building again, so the dead token is spent once."""
    from tests.authz.test_connection_skip_p3 import _expired_oauth, _provider, _status

    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    trigger, agent, _child, tool = await _trigger_tree(db, monkeypatch, subagent_required=False)
    server, mcp_tool = await add_server(db, owner=CALLER)
    server.credential_mode, server.credential_definition_key = "per_user", "mcp_oauth2"
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=mcp_tool.id))
    await db.commit()
    await bind(db, CALLER, "mcp_server", server.id, await _expired_oauth(db, CALLER))
    calls = _provider(monkeypatch, _status(400))

    claim = await _claim(db, trigger)

    assert isinstance(claim, TriggerClaim), claim
    assert calls == ["refresh-1"]
    assert [blocked.name for blocked in claim.blocked_tools] == [mcp_tool.name, tool.name]
