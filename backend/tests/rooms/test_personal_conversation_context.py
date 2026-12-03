"""A persisted room execution and the requester's personal chat have separate histories."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_reference.queries import ReferenceScope, message_target
from app.conversation_runs.inbox import AgentInput, InputSender, admit_inbox_post
from app.conversation_runs.sources import AgentSource
from app.models.conversation import Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.schemas.chat_resource_context import ChatResourceContextRequest, ChatResourceReference
from app.services.chat_resource_context import ChatResourceContextResolver, ResourceContextScope
from app.services.chat_resource_context_errors import ResourceContextNotFoundError
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution
from tests.test_chat_resource_context_support import seed_context_attachment


async def _personal(db: AsyncSession, rows: ExecutionRows) -> Conversation:
    conversation = Conversation(
        agent_id=rows.agent.id,
        agent_name_snapshot=rows.agent.name,
        last_activity_at=datetime.now(UTC),
        user_id=rows.actor.user_id,
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        title="Personal marker",
        source="ui",
    )
    db.add(conversation)
    await db.flush()
    return conversation


async def test_search_recent_and_goal_only_return_personal_chats(
    db: AsyncSession, client: AsyncClient
) -> None:
    rows = await seed_unit_room_execution(db)
    rows.conversation.title = "Hidden marker"
    personal = await _personal(db, rows)
    await db.commit()

    for path in ("/api/conversations/page", f"/api/agents/{rows.agent.id}/conversations/page"):
        for query in ("", "marker"):
            response = await client.get(path, params={"q": query, "limit": 1})
            assert response.status_code == 200
            page = response.json()
            assert [item["id"] for item in page["items"]] == [str(personal.id)]
            assert page["has_more"] is False
            assert str(rows.run.id) not in response.text
        response = await client.get(path, params={"q": "Hidden marker"})
        assert response.status_code == 200
        assert response.json()["items"] == []

    assert (await client.get(f"/api/conversations/{personal.id}/goal")).status_code == 200
    hidden = await client.get(f"/api/conversations/{rows.conversation.id}/goal")
    missing = await client.get(f"/api/conversations/{uuid4()}/goal")
    assert hidden.status_code == missing.status_code == 404
    assert hidden.json()["error"]["code"] == missing.json()["error"]["code"]


@pytest.mark.parametrize("source", ["conversation_message", "conversation_reply"])
async def test_bound_room_cannot_send_to_personal_chat(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, source: AgentSource
) -> None:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    rows = await seed_unit_room_execution(db)
    personal = await _personal(db, rows)
    await db.commit()
    bound = ReferenceScope(rows.actor, rows.agent.id, rows.conversation.id)
    assert await message_target(db, bound, personal.id) is None
    post = AgentInput(
        personal.id,
        rows.actor,
        source,
        "Shared room marker",
        str(uuid4()),
        InputSender(conversation_id=rows.conversation.id, run_id=rows.run.id),
    )
    with pytest.raises(HTTPException) as denied:
        await admit_inbox_post(db, post)
    assert denied.value.status_code == 404
    for model in (ConversationRunSteer, ConversationRunInput):
        assert (
            await db.scalar(
                select(func.count()).select_from(model).where(model.conversation_id == personal.id)
            )
            == 0
        )
    await db.refresh(personal)
    assert personal.memory_external_content_at is None


async def test_room_cannot_load_or_reauthorize_requesters_personal_resource_context(
    db: AsyncSession, tmp_path: Path
) -> None:
    rows = await seed_unit_room_execution(db)
    personal = await _personal(db, rows)
    upload = await seed_context_attachment(db, personal.id, tmp_path)
    await db.commit()
    request = ChatResourceContextRequest(
        resources=[ChatResourceReference(kind="file", id=upload.id)]
    )
    private_resolver = ChatResourceContextResolver(
        db, ResourceContextScope(rows.actor, rows.agent.id, personal.id)
    )
    snapshot = await private_resolver.resolve(request)
    assert snapshot.resources[0].text == "enqueue snapshot"
    room_resolver = ChatResourceContextResolver(
        db, ResourceContextScope(rows.actor, rows.agent.id, rows.conversation.id)
    )
    with pytest.raises(ResourceContextNotFoundError):
        await room_resolver.resolve(request)
    with pytest.raises(ResourceContextNotFoundError):
        await room_resolver.reauthorize(snapshot)
