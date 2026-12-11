"""Tool connection card, step 1-1, chat-owned start: a chat run whose optional tool has no
connection starts without it, and the worker's own start keeps that tool on the run
(``metadata_json["connection_skipped"]``).

The configuration comes from the real chat resolver (``resolve_agent_context``: planner,
credential resolver, ``build_tools_config``); only the LLM key lookup is stubbed. The run
is then started by ``prepare_owned_start``, the chat worker's own start.
"""

from __future__ import annotations

from time import monotonic

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.langgraph_agent_stream_runner import execute_agent_stream_langgraph
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.tool import AgentToolLink
from app.services import conversation_run_service as runs
from app.services import conversation_run_worker as worker
from app.services import conversation_stream_service as stream_service
from app.services.conversation_run_owned_start import prepare_owned_start
from tests.authz.d04_support import add_tool
from tests.authz.f05_support import per_user_tool
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent


async def test_the_chat_owned_start_keeps_the_skipped_optional_tool(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "prepared_run_lease_enabled", False)
    monkeypatch.setattr(worker, "async_session", TestSession)

    async def llm_key(*_a: object, **_k: object) -> str:
        return "sk-fixture"

    monkeypatch.setattr(stream_service, "resolve_llm_api_key_for_agent", llm_key)

    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None and conversation.agent_id is not None
    agent = await db.get_one(Agent, conversation.agent_id)
    # A required tool that needs no connection, and an optional per-user tool the caller
    # never connected.
    kept = await add_tool(db, owner=TEST_USER_ID)
    db.add(AgentToolLink(agent_id=agent.id, tool_id=kept.id, required=True))
    await db.commit()
    optional = await per_user_tool(db, agent, owner=TEST_USER_ID)

    context = unit_context(TEST_USER_ID)
    run = await runs.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=agent.id,
        context=context,
        source="chat",
        input_preview="hello",
    )
    await db.commit()
    user = CurrentUser(id=TEST_USER_ID, email="test@test.com", name="Test")
    cfg = await stream_service.resolve_agent_context(db, conversation_id, user, context=context)
    assert {str(config.get("tool_id")) for config in cfg.tools_config} == {str(kept.id)}

    start, _, _ = await prepare_owned_start(
        run_id=run.id,
        conversation_id=conversation_id,
        cfg=cfg,
        user=user,
        input_payload={"messages": [{"role": "user", "content": "hello"}]},
        moldy_source="chat",
        executor_fn=execute_agent_stream_langgraph,
        attachment_ids=None,
        config_transform=None,
        worker_instance_id="skip-worker",
        started_at=monotonic(),
        recovery_fence=None,
    )
    assert start.started

    async with TestSession() as fresh:
        stored = await fresh.get(ConversationRun, run.id)
        assert stored is not None and stored.status == "running"
        skipped = (stored.metadata_json or {}).get(requirements.SKIPPED_KEY)
    assert skipped is not None and len(skipped) == 1
    [item] = skipped
    assert (item["reason"], item["required"]) == ("missing", False)
    assert (item["resource"]["type"], item["resource"]["id"]) == ("tool", str(optional.id))
