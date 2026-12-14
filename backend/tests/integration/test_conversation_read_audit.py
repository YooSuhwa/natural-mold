"""A concurrent organization write must be able to lock the conversation it owns."""

from __future__ import annotations

import anyio
import pytest
from sqlalchemy import func, select

from app.dependencies import CurrentUser
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.organization import Organization
from app.services.chat.conversation_mutations import mark_conversation_read
from app.services.conversation_audit_service import record_conversation_audit
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)


@pytest.mark.integration
@pytest.mark.asyncio
async def test_read_audit_waits_for_organization_before_locking_conversation() -> None:
    sessions, engine = _postgres_session_factory()
    try:
        user_id, agent_id, conversation_id = await _seed_conversation(sessions)
        async with sessions() as writer, sessions() as reader:
            await writer.scalar(
                select(Organization.id).where(Organization.id == TEST_ORG_ID).with_for_update()
            )
            pid = await reader.scalar(select(func.pg_backend_pid()))
            writer_pid = await writer.scalar(select(func.pg_backend_pid()))
            assert isinstance(pid, int) and isinstance(writer_pid, int)

            async def read_and_audit() -> None:
                await mark_conversation_read(reader, conversation_id, unit_context(user_id))
                await record_conversation_audit(
                    reader,
                    user=CurrentUser(id=user_id, email="reader@example.com", name="Reader"),
                    request=None,
                    action="conversation.mark_read",
                    conversation_id=conversation_id,
                    agent_id=agent_id,
                )
                await reader.commit()

            with anyio.fail_after(10):
                async with anyio.create_task_group() as tasks:
                    tasks.start_soon(read_and_audit)
                    while True:
                        blockers = await writer.scalar(select(func.pg_blocking_pids(pid)))
                        assert isinstance(blockers, list)
                        if writer_pid in blockers:
                            break
                        await anyio.sleep(0.01)
                    locked = await writer.scalar(
                        select(Conversation.id)
                        .where(Conversation.id == conversation_id)
                        .with_for_update(nowait=True)
                    )
                    assert locked == conversation_id
                    await writer.commit()
            row = await writer.get(Conversation, conversation_id)
            assert row is not None and row.last_read_at is not None
            event = await writer.scalar(
                select(AuditEvent).where(
                    AuditEvent.action == "conversation.mark_read",
                    AuditEvent.target_id == str(conversation_id),
                )
            )
            assert event is not None and event.org_id == TEST_ORG_ID
    finally:
        await engine.dispose()
