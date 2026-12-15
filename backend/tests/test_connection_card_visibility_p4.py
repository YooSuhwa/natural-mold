"""P4 (1-5): who sees which details of a kept connection requirement.

The snapshot card shows what readiness shows the viewer (``config_viewable``): the
agent's owner sees the resource and its tools; a viewer who may not read the agent's
configuration, or one whose check could not be made, sees only the type and name.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from app.credentials import connection_requirements as requirements
from app.models.conversation import Conversation
from app.models.tool import AgentToolLink
from app.services.connection_publish import config_viewable_for
from tests.authz.d04_support import add_tool
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

OWNER = unit_context(TEST_USER_ID)
STRANGER = unit_context(uuid.uuid4())


async def _agent_id() -> uuid.UUID:
    conversation_id = await seed_conversation_with_agent()
    async with TestSession() as db:
        agent_id = await db.scalar(
            select(Conversation.agent_id).where(Conversation.id == conversation_id)
        )
    assert agent_id is not None
    return agent_id


@pytest.mark.asyncio
async def test_the_owner_may_view_the_agent_configuration() -> None:
    agent_id = await _agent_id()
    async with TestSession() as db:
        tool = await add_tool(db)
        db.add(AgentToolLink(agent_id=agent_id, tool_id=tool.id))
        await db.commit()
        assert await config_viewable_for(db, OWNER, agent_id) == {("tool", str(tool.id))}
        assert await config_viewable_for(db, STRANGER, agent_id) is False
        assert await config_viewable_for(db, OWNER, None) is False
        assert await config_viewable_for(db, OWNER, uuid.uuid4()) is False


@pytest.mark.asyncio
async def test_a_failed_check_hides_details_and_keeps_the_session_usable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent_id = await _agent_id()

    monkeypatch.setattr("app.services.readiness_service.agents_permissions", _raise)
    async with TestSession() as db:
        assert await config_viewable_for(db, OWNER, agent_id) is False
        assert await db.scalar(select(Conversation.id).limit(1)) is not None


async def _raise(*_a: object, **_k: object) -> object:
    raise RuntimeError("authz down")


def test_an_owner_repair_item_shows_the_resource_only_to_config_viewers() -> None:
    item = {
        "version": 1,
        "reason": "auth_needed",
        "phase": "start",
        "required": True,
        "resource": {"type": "mcp_server", "id": "srv-1", "name": "Slack"},
        "tool_names": ["slack_post"],
        "fixable_by": "me",
        "connect": {"kind": "oauth", "credential_id": "cred-1", "definition_key": "mcp_oauth2"},
        "subject_user_id": str(TEST_USER_ID),
    }

    viewer = requirements.to_public(item, viewer_user_id=STRANGER.user_id, can_view_config=True)
    hidden = requirements.to_public(item, viewer_user_id=STRANGER.user_id, can_view_config=False)

    assert viewer["reason"] == "owner_repair" and viewer["resource"]["id"] == "srv-1"
    assert viewer["tool_names"] == ["slack_post"]
    assert hidden["resource"] == {"type": "mcp_server", "name": "Slack"}
    assert hidden["tool_names"] == [] and "definition_key" not in hidden["connect"]
