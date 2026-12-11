"""Tool connection card, step 1-1, prepared trigger that falls back to the legacy invoke:
the claim records the root's left-out links, and the children are configured only in the
fallback. A child's optional tool left out there is still recorded on the run
(``metadata_json["connection_skipped"]``).
"""

from __future__ import annotations

from pathlib import Path

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.credentials import connection_requirements as requirements
from app.models.agent import Agent
from app.models.agent_subagent import AgentSubAgentLink
from app.models.tool import AgentToolLink, Tool
from tests.authz import prepared_materialization_testkit as kit
from tests.authz import prepared_trigger_testkit as tkit


@pytest.mark.asyncio
async def test_a_legacy_fallback_records_what_the_child_left_out(
    db: AsyncSession, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    seeded = await tkit.seed_trigger(db, stored_policy=False, with_child=True)
    agent = await db.get(Agent, seeded.graph.agent_id)
    assert agent is not None
    agent.model_params = {"recursion_limit": 50}  # a shape the lease does not support
    child_id = await db.scalar(
        select(AgentSubAgentLink.sub_agent_id).where(AgentSubAgentLink.parent_agent_id == agent.id)
    )
    context = seeded.graph.context
    # A trigger-safe tool of the child's that needs the owner's connection, which is missing.
    tool = Tool(
        user_id=context.user_id,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
        definition_key="naver_search_news",
        name="news",
        parameters={},
        credential_mode="per_user",
        credential_definition_key="naver_search",
    )
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=child_id, tool_id=tool.id))
    await db.commit()
    scripts: dict[str, list[AIMessage]] = {seeded.root_model: [AIMessage("done")]}
    harness = tkit.install(monkeypatch, tmp_path, seeded, scripts)

    await tkit.execute(seeded)

    assert harness.legacy_invokes == [tkit.INPUT] and harness.legacy_children
    (run,) = await tkit.trigger_runs(seeded)
    assert run.status == "success", run.error_message
    conversation_run = await tkit.conversation_run(run.conversation_run_id)
    skipped = (conversation_run.metadata_json or {}).get(requirements.SKIPPED_KEY)
    assert requirements.resources_of(skipped) == {("tool", str(tool.id))}
    assert kit.SENDS == []
