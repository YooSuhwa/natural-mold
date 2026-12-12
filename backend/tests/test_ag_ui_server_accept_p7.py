"""The server submits a command through the browser's acceptance path, without a request (2-5)."""

from __future__ import annotations

from uuid import UUID

import pytest
from ag_ui.core import RunAgentInput
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import CurrentUser
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.services.ag_ui_submission import accept_ag_ui_command
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent

pytestmark = pytest.mark.asyncio


def _wire(conversation_id: UUID, run_id: str, *, strategy: str = "enqueue") -> RunAgentInput:
    return RunAgentInput.model_validate(
        {
            "threadId": str(conversation_id),
            "runId": run_id,
            "messages": [{"id": f"local-{run_id}", "role": "user", "content": "hello"}],
            "forwardedProps": {"moldy": {"strategy": strategy}},
        }
    )


async def _accept(
    db: AsyncSession, wire: RunAgentInput, queue_order: tuple[int, int] | None = None
):
    conversation = await db.get(Conversation, UUID(wire.thread_id))
    assert conversation is not None
    return await accept_ag_ui_command(
        db,
        request=None,
        context=unit_context(TEST_USER_ID),
        user=CurrentUser(id=TEST_USER_ID, name="Test", email="test@test.com"),
        conversation=conversation,
        run_input=wire,
        queue_order=queue_order,
    )


async def _order(db: AsyncSession, input_id: UUID | None) -> tuple[int, int]:
    row = await db.get(ConversationRunInput, input_id)
    assert row is not None
    return row.priority, row.position


async def test_a_server_command_commits_once_and_audits_without_a_request(
    db: AsyncSession,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    wire = _wire(conversation_id, "moldy-conn-1")
    first = await _accept(db, wire)
    assert first.created and first.binding.input_id is not None
    db.expunge_all()
    again = await _accept(db, wire)
    assert (again.created, again.binding) == (False, first.binding)
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 1
    assert await db.get(AgUiCommandReceipt, (conversation_id, wire.run_id)) is not None
    audit = (
        await db.scalars(select(AuditEvent).where(AuditEvent.action == "conversation.message_send"))
    ).one()
    assert (audit.ip_address, audit.user_agent) == (None, None)


async def test_a_server_retry_keeps_the_place_it_is_given(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    earlier = await _accept(db, _wire(conversation_id, "browser-1"))
    later = await _accept(db, _wire(conversation_id, "browser-2"))
    assert await _order(db, earlier.binding.input_id) == (0, 1)
    assert await _order(db, later.binding.input_id) == (0, 2)
    kept = await _accept(db, _wire(conversation_id, "moldy-conn-2"), queue_order=(100, 1))
    assert await _order(db, kept.binding.input_id) == (100, 1)
    appended = await _accept(db, _wire(conversation_id, "browser-3"))
    assert await _order(db, appended.binding.input_id) == (0, 3)


async def test_a_server_command_cannot_interrupt_the_active_run(db: AsyncSession) -> None:
    conversation_id = await seed_conversation_with_agent()
    with pytest.raises(RuntimeError, match="cannot interrupt"):
        await _accept(db, _wire(conversation_id, "moldy-conn-3", strategy="interrupt"))
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0
    assert await db.get(AgUiCommandReceipt, (conversation_id, "moldy-conn-3")) is None
