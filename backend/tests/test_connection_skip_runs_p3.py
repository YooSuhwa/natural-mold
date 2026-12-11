"""Tool connection card, step 1-1: the run start keeps the optional tools a run starts
without on the run (``metadata_json["connection_skipped"]``), on the chat worker path and
on the prepared-lease path (the Agent API and trigger paths: ``test_connection_skip_p3``).
"""

from __future__ import annotations

import dataclasses
from pathlib import Path
from typing import Any

import pytest
from langchain_core.messages import AIMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_run_scope import RunConversationTarget, RunExecutionTarget
from app.credentials import connection_requirements as requirements
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services import conversation_run_service as runs
from app.services import conversation_run_worker as worker
from app.services import prepared_run_adapter as adapter
from tests.authz import prepared_adapter_testkit as akit
from tests.authz import prepared_materialization_testkit as kit
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

ITEM = {
    "version": 1,
    "reason": "missing",
    "required": False,
    "resource": {"type": "tool", "id": "t-1", "name": "Search"},
    "tool_names": ["Search"],
    "subject_user_id": str(TEST_USER_ID),
}


async def test_the_chat_running_transition_keeps_the_skipped_tools(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None and conversation.agent_id is not None
    context = unit_context(TEST_USER_ID)
    run = await runs.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,
        context=context,
        source="chat",
        input_preview="skip",
    )
    await db.commit()
    target = RunExecutionTarget(
        run.id, RunConversationTarget(conversation_id, conversation.agent_id, context)
    )
    monkeypatch.setattr(worker, "async_session", TestSession)
    loaded, started = await worker._transition_to_running(
        target, worker_instance_id="skip", connection_skipped=[ITEM]
    )
    assert started and loaded is not None
    async with TestSession() as fresh:
        stored = await fresh.get(ConversationRun, run.id)
        assert stored is not None
        assert (stored.metadata_json or {})[requirements.SKIPPED_KEY] == [ITEM]


async def test_the_prepared_lease_keeps_the_skipped_tools(
    concurrent_sqlite_sessions: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Own SQLite transactions: the lease's other sessions must not roll this one back."""
    kit.fresh_registry(monkeypatch)
    akit.patch_keys(monkeypatch)
    async with TestSession() as session:
        seeded = await akit.seed(session)
    resolve = adapter.chat_config_resolver(seeded.user, seeded.graph.context)

    async def with_skipped(db: AsyncSession, run: ConversationRun) -> Any:
        cfg = await resolve(db, run)
        assert cfg.access_plan is not None
        cfg.access_plan = dataclasses.replace(cfg.access_plan, connection_skipped=(ITEM,))
        return cfg

    prepare = akit.resolver(seeded, tmp_path, resolve_config=with_skipped)
    scripts = {seeded.root_model: [AIMessage(content="ok")], seeded.child_model: []}
    await akit.materialize(seeded, prepare, scripts)
    async with TestSession() as fresh:
        stored = await fresh.get(ConversationRun, seeded.run_id)
        assert stored is not None and stored.status == "running"
        assert (stored.metadata_json or {})[requirements.SKIPPED_KEY] == [ITEM]
