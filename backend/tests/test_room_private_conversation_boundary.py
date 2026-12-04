from uuid import uuid4

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import service as approvals
from app.authz.conversation_scope import (
    can_read_conversation_run_id,
    conversation_read_predicate,
    readable_conversation,
)
from app.authz.published_conversation import PublishedConversationContext
from app.config import settings
from app.conversation_runs.inbox import AgentInput, InputSender, StartedInput, admit_inbox_post
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from tests.authz.g03_support import (
    ag_ui_run_input,
    approval_payload,
    seed_conversation,
    seed_interrupted,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID


async def test_personal_commands_and_published_shares_require_a_personal_conversation(
    db: AsyncSession, client: AsyncClient
) -> None:
    conversation = await seed_conversation(db)
    context = unit_context(TEST_USER_ID)
    share = PublishedConversationContext(
        context.org_id,
        context.tenant_id,
        context.user_id,
        published_conversation_id=conversation.id,
    )
    predicate = conversation_read_predicate(conversation.id, context)
    assert predicate is not None
    assert await db.scalar(select(predicate)) is True
    assert await readable_conversation(db, conversation, share) is conversation
    conversation.source = "room"
    await db.commit()
    assert await db.scalar(select(predicate)) is False
    assert await readable_conversation(db, conversation, share) is None
    assert not await can_read_conversation_run_id(db, conversation, None, context)

    target = f"/api/conversations/{conversation.id}/ag-ui/runs"
    request_id = str(uuid4())
    for body in (
        ag_ui_run_input(conversation.id),
        ag_ui_run_input(
            conversation.id,
            runId=f"mctl1:steer:{request_id}",
            messages=[],
            forwardedProps={
                "moldy": {
                    "operation": "steer",
                    "requestId": request_id,
                    "targetRunId": str(uuid4()),
                    "text": "계속",
                }
            },
        ),
    ):
        response = await client.post(target, json=body)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "CONVERSATION_NOT_FOUND"
    for model in (ConversationRun, ConversationRunInput, ConversationRunSteer, AgUiCommandReceipt):
        assert await db.scalar(select(func.count()).select_from(model)) == 0


@pytest.mark.parametrize("direct", [True, False], ids=["direct", "agent"])
async def test_direct_and_agent_inbox_posts_reject_room_targets(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, direct: bool
) -> None:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    target = await seed_conversation(db)
    sender = await seed_conversation(db)
    target.source = "room"
    run = ConversationRun(
        conversation_id=target.id,
        agent_id=target.agent_id,
        org_id=target.org_id,
        tenant_id=target.tenant_id,
        user_id=target.user_id,
        source="chat",
        run_source="CHAT",
        status="running",
        is_active=True,
    )
    db.add(run)
    await db.commit()
    context = unit_context(TEST_USER_ID)
    post = (
        StartedInput(run, context, "direct", {"messages": []}, [])
        if direct
        else AgentInput(
            target.id,
            context,
            "conversation_message",
            "확인",
            "reply",
            InputSender(conversation_id=sender.id, run_id=uuid4()),
        )
    )
    with pytest.raises(HTTPException) as denied:
        await admit_inbox_post(db, post)
    assert denied.value.status_code == 404
    assert await db.scalar(select(func.count()).select_from(ConversationRunSteer)) == 0
    assert await db.scalar(select(func.count()).select_from(ConversationRunInput)) == 0
    assert target.memory_external_content_at is None


async def test_personal_approval_inbox_cannot_decide_an_unbound_room_attempt(
    db: AsyncSession, client: AsyncClient
) -> None:
    conversation = await seed_conversation(db)
    payload = approval_payload()
    run = await db.get(ConversationRun, await seed_interrupted(db, conversation, payload))
    assert run is not None
    [approval] = await approvals.record_pending(
        db, run, [approvals.PendingInterrupt("intr-1", payload)], origin=approvals.RunOrigin()
    )
    await db.commit()
    response = await client.get("/api/approvals")
    assert [item["id"] for item in response.json()["items"]] == [str(approval.id)]
    conversation.source = "room"
    await db.commit()
    assert (await client.get("/api/approvals")).json()["items"] == []
    assert (await client.get("/api/approvals/pending-count")).json() == {"count": 0}
    decision = await client.post(
        f"/api/approvals/{approval.id}/decision",
        json={"decisions": [{"type": "approve"}, {"type": "approve"}]},
    )
    assert decision.status_code == 404
    await db.refresh(approval)
    assert (approval.status, approval.resumed_run_id) == ("pending", None)
