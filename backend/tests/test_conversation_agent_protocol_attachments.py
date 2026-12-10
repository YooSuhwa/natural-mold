from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.message_attachment import MessageAttachment
from app.services import conversation_run_queue_worker
from tests.authz.g03_support import ag_ui_run_input, seed_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_chat_resource_context_support import input_for_command


async def _seed_attachment(db: AsyncSession) -> MessageAttachment:
    attachment = MessageAttachment(
        user_id=TEST_USER_ID,
        filename="plan.pdf",
        mime_type="application/pdf",
        size_bytes=1234,
        storage_path="uploads/plan.pdf",
        url="/api/uploads/plan.pdf",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(attachment)
    await db.commit()
    return attachment


async def test_ag_ui_send_binds_attachments_and_carries_ids_to_the_worker(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    detached_reader: list[str],
) -> None:
    conversation = await seed_conversation(db)
    attachment = await _seed_attachment(db)
    started: dict[str, Any] = {}

    async def capture(**kwargs: Any) -> None:
        started.update(kwargs)

    monkeypatch.setattr(conversation_run_queue_worker, "start_conversation_run", capture)
    response = await client.post(
        f"/api/conversations/{conversation.id}/ag-ui/runs",
        json=ag_ui_run_input(
            conversation.id,
            runId="attach-1",
            messages=[{"id": "message-1", "role": "user", "content": "please review"}],
            forwardedProps={"moldy": {"attachmentIds": [str(attachment.id)]}},
        ),
    )
    assert response.status_code == 200, response.text
    assert detached_reader == ["attach-1"]
    await db.refresh(attachment)
    assert attachment.conversation_id == conversation.id
    assert started["attachment_ids"] == [attachment.id]
    assert started["moldy_source"] == "chat"
    persisted = await input_for_command(db, conversation.id, "attach-1")
    assert persisted.run_id == started["run_id"]
    assert persisted.attachment_ids == [str(attachment.id)]
    assert persisted.input_payload == started["input_payload"]
    assert set(persisted.input_payload) == {"messages"}
    messages = persisted.input_payload["messages"]
    assert isinstance(messages, list) and messages
    message = messages[0]
    assert isinstance(message, dict) and message["content"] == "please review"
