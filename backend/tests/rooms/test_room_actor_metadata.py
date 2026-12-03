"""The Room dispatch check reads fresh authority metadata for the executing actor."""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import update
from sqlalchemy.exc import InvalidRequestError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.room_actor_metadata import load_room_actor_metadata
from app.authz.runtime import legacy_service
from app.authz.runtime_access_planner import RuntimeAccessPlanner
from app.models.agent import AGENT_RUNTIME_PROFILE_BUILDER
from app.models.agent_subagent import AgentSubAgentLink
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.skill import AgentSkillLink
from app.models.tool import AgentToolLink
from app.services.chat_service import get_agent_with_tools
from tests.authz.d04_support import OTHER_ORG_ID, add_server, add_tool, seed_scope
from tests.authz.e01_support import add_agent, add_credential, add_skill
from tests.authz.f05_support import identity
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID


@pytest.mark.parametrize("root", [True, False], ids=["root", "child"])
async def test_metadata_covers_the_legacy_planner_without_reading_payloads(
    db: AsyncSession, root: bool
) -> None:
    await seed_scope(db)
    parent, child = await add_agent(db), await add_agent(db)
    server, mcp_tool = await add_server(db)
    tool = await add_tool(db)
    skill = await add_skill(db, owner=TEST_USER_ID, slug="metadata-only")
    credential = await add_credential(db)
    server.credential_id = tool.credential_id = credential.id
    db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=child.id))
    for actor in (parent, child):
        actor.llm_credential_id = credential.id
        db.add_all(
            [
                AgentMcpToolLink(agent_id=actor.id, mcp_tool_id=mcp_tool.id),
                AgentToolLink(agent_id=actor.id, tool_id=tool.id),
                AgentSkillLink(agent_id=actor.id, skill_id=skill.id),
            ]
        )
    await db.commit()
    actor_id = parent.id if root else child.id
    child_id, tool_id, mcp_id, skill_id = child.id, tool.id, mcp_tool.id, skill.id
    context = unit_context(TEST_USER_ID)
    db.expunge_all()

    with queue_resource_sql(db) as statements:
        loaded = await load_room_actor_metadata(db, context, actor_id, root=root)
        assert loaded is not None
        planner = RuntimeAccessPlanner(context, identity(loaded), authz=legacy_service())
        plan = await planner.plan(loaded, root=root)
        assert [link.tool_id for link in plan.tool_links] == [tool_id]
        assert [link.mcp_tool_id for link in plan.mcp_tool_links] == [mcp_id]
        assert [link.skill_id for link in plan.skill_links] == [skill_id]
        assert [link.sub_agent_id for link in plan.sub_agent_links] == ([child_id] if root else [])
        with pytest.raises(InvalidRequestError, match="raiseload"):
            _ = loaded.system_prompt
        with pytest.raises(InvalidRequestError, match="raiseload"):
            _ = loaded.mcp_tool_links[0].mcp_tool.server.headers

    sql = "\n".join(statements).lower()
    assert ("agent_subagents" in sql) == root
    for private in (
        ".system_prompt",
        ".model_params",
        ".middleware_configs",
        ".data_encrypted",
        ".base_url",
        ".parameters",
        ".url",
        ".command",
        ".args",
        ".env_vars",
        ".headers",
        ".config",
        ".credential_requirements",
        ".storage_path",
        ".package_metadata",
        ".pending_definition",
        ".description",
        "message_attachments",
        "conversation_artifacts",
        "message_events",
        "room_messages",
    ):
        assert private not in sql, private

    previous = loaded.mcp_tool_links[0].mcp_tool
    assert previous.review_state == "approved"
    await db.execute(
        update(McpTool).where(McpTool.id == mcp_id).values(review_state="rejected"),
        execution_options={"synchronize_session": False},
    )
    fresh = await load_room_actor_metadata(db, context, actor_id, root=root)
    assert fresh is not None and fresh.mcp_tool_links[0].mcp_tool.review_state == "rejected"


async def test_metadata_requires_an_active_standard_agent_in_the_exact_scope(
    db: AsyncSession,
) -> None:
    await seed_scope(db)
    actor = await add_agent(db)
    context = unit_context(TEST_USER_ID)
    for foreign in (replace(context, org_id=OTHER_ORG_ID), replace(context, tenant_id=uuid4())):
        assert await load_room_actor_metadata(db, foreign, actor.id, root=False) is None

    actor.runtime_profile = AGENT_RUNTIME_PROFILE_BUILDER
    await db.flush()
    assert await load_room_actor_metadata(db, context, actor.id, root=False) is None
    actor.runtime_profile = "standard"
    actor.archived_at = datetime.now(UTC)
    await db.flush()
    assert await load_room_actor_metadata(db, context, actor.id, root=False) is None

    parent = await add_agent(db)
    db.add(AgentSubAgentLink(parent_agent_id=parent.id, sub_agent_id=actor.id))
    await db.flush()
    assert await load_room_actor_metadata(db, context, parent.id, root=True) is None
    assert await load_room_actor_metadata(db, context, parent.id, root=False) is not None


async def test_metadata_isolated_from_an_already_loaded_runtime_graph(db: AsyncSession) -> None:
    await seed_scope(db)
    root, child = await add_agent(db), await add_agent(db)
    server, tool = await add_server(db)
    credential = await add_credential(db)
    root.system_prompt, child.system_prompt = "parent instructions", "child instructions"
    tool.description = "tool details"
    server.headers = {"X-Example": "dummy"}
    server.credential_id = credential.id
    db.add_all(
        [
            AgentSubAgentLink(parent_agent_id=root.id, sub_agent_id=child.id),
            AgentMcpToolLink(agent_id=child.id, mcp_tool_id=tool.id),
        ]
    )
    await db.commit()
    context = unit_context(TEST_USER_ID)
    root_id = root.id
    db.expunge_all()
    original = await get_agent_with_tools(db, root_id, context)
    assert original is not None
    original_child = original.sub_agent_links[0].sub_agent
    original_tool = original_child.mcp_tool_links[0].mcp_tool
    original_server = original_tool.server
    original_credential = original_server.credential
    assert original_credential is not None

    projected = await load_room_actor_metadata(db, context, root_id, root=True)
    assert projected is not None
    projected_child = projected.sub_agent_links[0].sub_agent
    projected_tool = projected_child.mcp_tool_links[0].mcp_tool
    projected_server = projected_tool.server
    projected_credential = projected_server.credential
    assert projected_credential is not None
    with queue_resource_sql(db) as statements:
        for metadata, full, field, value in (
            (projected, original, "system_prompt", "parent instructions"),
            (projected_child, original_child, "system_prompt", "child instructions"),
            (projected_tool, original_tool, "description", "tool details"),
            (projected_server, original_server, "headers", {"X-Example": "dummy"}),
            (projected_credential, original_credential, "data_encrypted", "x"),
        ):
            assert metadata is not full, field
            with pytest.raises(InvalidRequestError, match="raiseload"):
                getattr(metadata, field)
            assert getattr(full, field) == value
        assert original.sub_agent_links[0].sub_agent is original_child
        assert original_child.mcp_tool_links[0].mcp_tool is original_tool
        assert original_tool.server is original_server
        assert original_server.credential is original_credential
    assert statements == []
