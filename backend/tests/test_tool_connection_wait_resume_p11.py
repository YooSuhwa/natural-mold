"""A resume run that fails for a connection when its deferred delivery starts it does not
wait (2-3, 2-A16).

The confirmed approval is accepted as a sealed delivery and started later by
``dispatch_ag_ui_run_here``. By then the agent has a required per-user tool the caller
never connected, and the start fails where its tools are resolved: in the delivery itself
(``_fail_before_start``), or in the resume executor the delivery started (the run's failing
transition). Either way the run ends failed with the stage-1 card (1-5). A resume run is no
chat turn the server could retry, so nothing waits, not even on the chat input of the turn
it continues, and the queue behind it keeps moving.

Acceptance, delivery, tool resolution and the failure bookkeeping are real; only the LLM
key lookup and the model stream are stubbed (the P4 harness). On the legacy executor
route the stubbed stream resolves the run's tools again, as its graph preparation does.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import select

from app.agent_runtime import langgraph_agent_stream_runner
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool import AgentToolLink, Tool
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import conversation_run_queue_service, conversation_run_queue_worker
from app.services import conversation_stream_service as stream_service
from tests.conftest import TestSession, override_get_current_user
from tests.test_ag_ui_pending_checkpoint import PausedChat
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_connection_card_deferred_p4 import (
    _accepted_resume,
    _deliver,
    _resolution_errors,
    _stored,
    _streams,
)
from tests.test_connection_card_deferred_p4 import _card_on as _card_on

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _wait_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)


async def _turn_input(chat: PausedChat) -> None:
    """The chat input of the turn that paused on the approval, claimed by its run (as the
    AG-UI start leaves it)."""
    chat.db.add(
        ConversationRunInput(
            conversation_id=chat.conversation.id,
            agent_id=chat.run.agent_id,
            user_id=chat.context.user_id,
            run_id=chat.run.id,
            client_request_id="turn-1",
            status="claimed",
            source="chat",
            position=1,
            input_payload={"messages": [{"role": "user", "content": "save the note"}]},
        )
    )
    await chat.db.commit()


async def _later_input(chat: PausedChat) -> UUID:
    async with TestSession() as db:
        later = await conversation_run_queue_service.enqueue_input(
            db,
            conversation_id=chat.conversation.id,
            context=chat.context,
            client_request_id="turn-2",
            source="chat",
            input_payload={"messages": [{"role": "user", "content": "and then this"}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        await db.commit()
        return later.id


async def _unconnected_required_tool(chat: PausedChat) -> UUID:
    """Link a required per-user tool the caller never connected to the agent."""
    context = chat.context
    async with TestSession() as db:
        tool = Tool(
            user_id=context.user_id,
            org_id=context.org_id,
            tenant_id=context.tenant_id,
            definition_key="http_request",
            name="crm_lookup",
            parameters={},
            credential_mode="per_user",
            credential_definition_key="http_bearer",
        )
        db.add(tool)
        await db.flush()
        db.add(AgentToolLink(agent_id=chat.run.agent_id, tool_id=tool.id, required=True))
        await db.commit()
        return tool.id


async def _assert_the_card_only(chat: PausedChat, run: ConversationRun, tool_id: UUID) -> None:
    assert (run.status, run.error_code) == ("failed", "credential_binding_required")
    stored = (run.metadata_json or {})[requirements.CONNECTION_KEY]
    assert requirements.resources_of(stored) == {("tool", str(tool_id))}
    assert [item["reason"] for item in stored] == ["missing"]
    async with TestSession() as db:
        waits = list(
            await db.scalars(
                select(ToolConnectionWait.id).where(
                    ToolConnectionWait.conversation_id == chat.conversation.id
                )
            )
        )
    assert waits == []


async def _claim(chat: PausedChat) -> UUID | None:
    async with TestSession() as db:
        claimed = await conversation_run_queue_service.claim_next_input(
            db, conversation_id=chat.conversation.id, context=chat.context
        )
        await db.commit()
    return None if claimed is None else claimed.input.id


async def test_a_resume_run_its_delivery_cannot_start_does_not_wait(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A16: the delivery's own tool resolution fails; the run fails with the resolver's
    code and the requirement kept for the card, the model never starts, nothing waits, and
    the chat input queued behind it is claimed as usual."""
    await _turn_input(chat)
    run_id = await _accepted_resume(chat, monkeypatch)
    tool_id = await _unconnected_required_tool(chat)
    later_id = await _later_input(chat)
    seen = _streams(monkeypatch)
    raised = _resolution_errors(monkeypatch)

    returned, launched = await _deliver(run_id)

    assert [getattr(error, "code", None) for error in raised] == ["credential_binding_required"]
    assert seen == [] and not launched
    assert returned is not None and returned.status == "failed"
    await _assert_the_card_only(chat, await _stored(run_id), tool_id)
    assert await _claim(chat) == later_id


async def test_a_resume_run_its_executor_cannot_start_does_not_wait(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A16: the delivery resolved the run's tools and started the resume executor; the
    required tool linked after that fails the executor's own resolution. The failing
    transition keeps the card and opens no wait, the model never starts, and the queue
    the run wakes when it ends can claim the chat input queued behind it."""
    await _turn_input(chat)
    run_id = await _accepted_resume(chat, monkeypatch)
    later_id = await _later_input(chat)
    linked: list[UUID] = []
    streamed: list[object] = []
    woken: list[UUID] = []

    async def preparing(cfg: object, **_kwargs: Any) -> AsyncIterator[str]:
        linked.append(await _unconnected_required_tool(chat))
        async with TestSession() as session:
            await stream_service.resolve_agent_context(
                session,
                chat.conversation.id,
                await override_get_current_user(),
                context=chat.context,
            )
        streamed.append(cfg)
        yield ""

    async def wake(conversation_id: UUID) -> None:
        woken.append(conversation_id)

    monkeypatch.setattr(langgraph_agent_stream_runner, "_run_langgraph_agent_stream", preparing)
    monkeypatch.setattr(conversation_run_queue_worker, "dispatch_next_for_conversation", wake)

    returned, launched = await _deliver(run_id)

    assert launched and streamed == []
    assert returned is not None and woken == [chat.conversation.id]
    [tool_id] = linked
    await _assert_the_card_only(chat, await _stored(run_id), tool_id)
    assert await _claim(chat) == later_id
