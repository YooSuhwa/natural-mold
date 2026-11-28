"""Personal export uses the selected branch, the private resource scope and viewer policy."""

import uuid
from unittest.mock import patch

from httpx import AsyncClient
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import update

from app.guardrails.history import REFUSED_INPUT_TEXT, REFUSED_INPUTS
from app.models.conversation import Conversation
from app.services.thread_branch_service import _CheckpointSlim
from tests.conftest import TestSession
from tests.test_thread_branch import _FakeCheckpointer, _seed_agent_and_conv


async def test_export_preserves_the_selected_branch_but_applies_sibling_refusal(
    client: AsyncClient,
) -> None:
    _, conversation_id = await _seed_agent_and_conv()
    private = "owner-only export fixture"
    user = HumanMessage(id=str(uuid.uuid4()), content=private)
    hint = AIMessage(
        content="policy notice", id="refused", response_metadata={REFUSED_INPUTS: [user.id]}
    )
    answer = AIMessage(content="other branch answer", id="ordinary")
    checkpoints = [
        _CheckpointSlim("refused", "start", [user, hint]),
        _CheckpointSlim("selected", "start", [user, answer]),
        _CheckpointSlim("start", None, [user]),
    ]
    async with TestSession() as session:
        await session.execute(
            update(Conversation)
            .where(Conversation.id == conversation_id)
            .values(title=private, active_branch_checkpoint_id="selected")
        )
        await session.commit()
    url = f"/api/conversations/{conversation_id}/messages"
    with patch(
        "app.agent_runtime.checkpointer.get_checkpointer",
        return_value=_FakeCheckpointer(checkpoints),
    ):
        owner = await client.get(url)
        export = await client.get(url, params={"view": "export"})
    assert owner.status_code == export.status_code == 200
    assert owner.json()["messages"][0]["content"] == private
    assert private not in export.text
    data = export.json()
    assert data["active_checkpoint_id"] == "selected"
    assert [m["content"] for m in data["messages"]] == [REFUSED_INPUT_TEXT, "other branch answer"]
    assert data["export_title"] is None

    async with TestSession() as session:
        await session.execute(
            update(Conversation)
            .where(Conversation.id == conversation_id)
            .values(user_id=uuid.uuid4())
        )
        await session.commit()
    other_owner = await client.get(url, params={"view": "export"})
    missing = await client.get(f"/api/conversations/{uuid.uuid4()}/messages?view=export")
    assert other_owner.status_code == missing.status_code == 404


async def test_export_waits_for_the_turn_verdict(client: AsyncClient) -> None:
    from app.models.conversation_run import ConversationRun
    from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
    from tests.conftest import TEST_USER_ID

    agent_id, conversation_id = await _seed_agent_and_conv()
    async with TestSession() as db:
        db.add(
            ConversationRun(
                id=uuid.uuid4(),
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                user_id=TEST_USER_ID,
                agent_id=agent_id,
                conversation_id=conversation_id,
                source="chat",
                status="running",
                is_active=True,
                input_preview="unchecked fixture",
            )
        )
        await db.commit()
    response = await client.get(f"/api/conversations/{conversation_id}/messages?view=export")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conversation_export_run_active"
    assert "unchecked fixture" not in response.text
