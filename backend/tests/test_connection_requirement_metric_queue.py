"""Rollout observation "사유별 연결 요구 수" on the chat path: a send is resolved at
admission and again when the queue launches it, and its left-out optional tool is counted
once, at admission."""

from __future__ import annotations

import asyncio
import logging
import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_conversation_agent_id
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services import (
    conversation_run_queue_worker,
    conversation_run_service,
    conversation_run_worker,
)
from tests.authz.f05_support import per_user_tool
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_support import input_for_command

pytestmark = pytest.mark.usefixtures("detached_reader")

METRIC = "metric=tool_connection_requirement"


async def _active_run(db: AsyncSession, conversation_id: uuid.UUID) -> ConversationRun:
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    active = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=unit_context(TEST_USER_ID),
        source="chat",
        input_preview="active",
    )
    await conversation_run_service.transition_run(
        db, active, "running", worker_instance_id="remote-worker"
    )
    return active


@pytest.mark.asyncio
async def test_a_queued_send_counts_its_left_out_tool_once(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    caplog.set_level(logging.INFO)
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None and conversation.agent_id is not None
    await per_user_tool(db, await db.get_one(Agent, conversation.agent_id), owner=TEST_USER_ID)
    active = await _active_run(db, conversation_id)
    await db.commit()

    body = ag_ui_run_input(
        conversation_id,
        runId="metric-queued-send",
        messages=[{"id": "turn", "role": "user", "content": "hello"}],
    )
    accepted = await client.post(f"/api/conversations/{conversation_id}/ag-ui/runs", json=body)
    assert accepted.status_code == 200, accepted.text
    await conversation_run_service.transition_run(db, active, "completed")
    await db.commit()

    await conversation_run_queue_worker.dispatch_next_for_conversation(conversation_id)

    queued = await input_for_command(db, conversation_id, "metric-queued-send")
    await db.refresh(queued)
    assert queued.run_id is not None
    task = conversation_run_worker.get_run_task_registry().get(queued.run_id)
    if task is not None:
        await asyncio.gather(task, return_exceptions=True)
    launched = await db.get(ConversationRun, queued.run_id)
    assert launched is not None
    await db.refresh(launched)
    skipped = (launched.metadata_json or {}).get("connection_skipped") or []
    assert [item["reason"] for item in skipped] == ["missing"]
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith(METRIC)]
    assert lines == [
        f"{METRIC} phase=admission reason=missing required=false resource_type=tool fixable_by=me"
    ]


@pytest.mark.asyncio
async def test_a_left_out_tool_recorded_by_a_rolled_back_start_is_not_counted(
    db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    """A prepared start that falls back rolls its record back; the legacy start records the
    same tool again and is the one counted."""
    caplog.set_level(logging.INFO)
    conversation_id = await seed_conversation_with_agent()
    run = await _active_run(db, conversation_id)
    await db.commit()
    item = {
        "phase": "admission",
        "reason": "missing",
        "required": False,
        "fixable_by": "me",
        "resource": {"type": "tool", "id": str(uuid.uuid4()), "name": "Search"},
    }

    requirements.record_skipped(run, [item])
    await db.rollback()
    assert [r for r in caplog.records if r.getMessage().startswith(METRIC)] == []

    await db.refresh(run)
    requirements.record_skipped(run, [item])
    await db.commit()
    lines = [r.getMessage() for r in caplog.records if r.getMessage().startswith(METRIC)]
    assert lines == [
        f"{METRIC} phase=admission reason=missing required=false resource_type=tool fixable_by=me"
    ]
