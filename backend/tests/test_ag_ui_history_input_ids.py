"""A legacy user UUID gets server provenance only through the exact scoped AG-UI receipt."""

from datetime import UTC, datetime
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langchain_core.messages import HumanMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation_run_input import ConversationRunInput, JsonValue
from app.models.organization import Tenant
from app.schemas.conversation import MessageResponse
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.ag_ui_history_input_ids import verified_transcript_input_ids
from app.services.ag_ui_start_input import start_message_id, web_request_id
from app.services.thread_branch_service import _CheckpointSlim
from tests.authz.unit_scope_fixture import unit_context
from tests.test_ag_ui_command_receipts import _run
from tests.test_ag_ui_v1_read_recovery import _sign_in
from tests.test_conversation_run_message_links import _seed_conversation
from tests.test_thread_branch import _FakeCheckpointer


async def test_legacy_receipt_proves_the_old_graph_uuid_only_for_its_user_and_turn(
    db: AsyncSession, raw_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    thread = UUID("15f7a82c-2dea-4c37-8d1f-9e00129f8351")
    agent, conv = await _seed_conversation(db, conversation_id=thread)
    context = unit_context(conv.user_id)
    run = await _run(db, thread, agent.id, context)
    public_run = "normal-run"
    graph_id = start_message_id(thread, public_run, "normal-message-10")
    # A real pre-gate UUIDv5 spans two groups with the postal-code shape 624-585.
    assert graph_id == "6fd95fcf-c624-585f-aa52-acef6db709f4"
    body = "Recipient fixture@history-proof.invalid is synthetic."
    message: dict[str, JsonValue] = {"role": "user", "id": graph_id, "content": body}
    queued = ConversationRunInput(
        id=UUID(graph_id),
        user_id=conv.user_id,
        conversation_id=thread,
        agent_id=agent.id,
        run_id=run.id,
        source="chat",
        status="claimed",
        position=1,
        client_request_id=web_request_id(public_run),
        input_payload={"messages": [message]},
    )
    db.add(queued)
    await db.flush()
    receipt = AgUiCommandReceipt(
        conversation_id=thread,
        public_run_id=public_run,
        input_id=queued.id,
        request_digest="a" * 64,
        tenant_id=context.tenant_id,
        org_id=context.org_id,
        user_id=context.user_id,
    )
    db.add(receipt)
    tenant = await db.get(Tenant, context.tenant_id)
    assert tenant is not None
    tenant.settings = {
        **(tenant.settings or {}),
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
    }
    await db.commit()
    _sign_in(raw_client)
    saver = _FakeCheckpointer(
        [_CheckpointSlim("selected", None, [HumanMessage(id=graph_id, content=body)])]
    )
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    for view in ("owner", "export"):
        response = await raw_client.get(
            f"/api/conversations/{conv.id}/messages", params={"view": view}
        )
        assert response.status_code == 200, response.text
        assert "fixture@history-proof.invalid" not in response.text
        [visible] = response.json()["messages"]
        assert visible["id"] == visible["runtime_message_id"] == graph_id
        assert visible["content"] == "Recipient [이메일] is synthetic."

    row = MessageResponse(
        id=queued.id,
        runtime_message_id=graph_id,
        conversation_id=thread,
        role="user",
        content=body,
        created_at=datetime.now(UTC),
    )

    assert await verified_transcript_input_ids(db, thread, context, [row]) == {graph_id}
    assert not await verified_transcript_input_ids(db, thread, context, [row, row])
    assert not await verified_transcript_input_ids(db, thread, unit_context(uuid4()), [row])
    for update in (
        {"role": "assistant"},
        {"is_steer": True},
        {"runtime_message_id": str(uuid4())},
        {"conversation_id": uuid4()},
        {"content": "A different checkpoint row"},
    ):
        assert not await verified_transcript_input_ids(
            db, thread, context, [row.model_copy(update=update)]
        )

    queued.client_request_id = web_request_id("a different run")
    await db.flush()
    assert not await verified_transcript_input_ids(db, thread, context, [row])
    queued.client_request_id = web_request_id(public_run)
    invalid_rows: tuple[list[JsonValue], ...] = (
        [message, message],
        [{**message, "id": str(uuid4())}],
        [{**message, "role": "assistant"}],
        [{**message, "subagentRunId": "child"}],
    )
    for stored in invalid_rows:
        queued.input_payload = {"messages": stored}
        await db.flush()
        assert not await verified_transcript_input_ids(db, thread, context, [row])
    queued.input_payload = {"messages": [message]}
    await db.delete(receipt)
    await db.flush()
    assert not await verified_transcript_input_ids(db, thread, context, [row])
    await db.commit()
    unavailable = await raw_client.get(f"/api/conversations/{conv.id}/messages")
    assert unavailable.status_code == 422
    assert unavailable.json()["error"]["code"] == "CONVERSATION_GATE_POLICY_BLOCKED"
    assert graph_id not in unavailable.text and body not in unavailable.text
