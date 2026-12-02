"""A protected continuation can reuse a server-issued legacy user ID from its web receipt."""

import json
from dataclasses import replace
from functools import partial
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_events import stored_protocol_event
from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.agent_runtime.runtime_agent_builder import build_agent
from app.conversation_gate.checkpoint import ProtectedCheckpointSaver
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import checked_history_input_id, historical_input_scope
from app.conversation_gate.ingress import inspect_public_run_id
from app.conversation_gate.model_middleware import chat_model_build
from app.conversation_gate.native_fields import protect_native_fields
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation_run_input import ConversationRunInput
from app.services.ag_ui_history_input_ids import is_receipted_input
from app.services.ag_ui_start_input import start_message_id
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import unit_context
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_ag_ui_command_receipts import _run
from tests.test_conversation_run_message_links import _seed_conversation
from tests.test_guardrail_middleware import RecordingModel

_THREAD = UUID("15f7a82c-2dea-4c37-8d1f-9e00129f8351")
_PUBLIC_RUN = "normal-run"
_PUBLIC_MSG = "normal-message-10"
# The old pre-gate web send creates a UUIDv5 with a local postal candidate crossing a dash.
_LEGACY_ID = "6fd95fcf-c624-585f-aa52-acef6db709f4"


@pytest.mark.usefixtures("detached_reader")
async def test_old_web_receipt_restores_the_exact_human_identity_without_restoring_pii(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, conversation = await _seed_conversation(db, conversation_id=_THREAD)
    await db.commit()
    context = unit_context(conversation.user_id)
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", AsyncMock())
    marker = "old.contact@example.invalid"
    request = ag_ui_run_input(
        _THREAD,
        runId=_PUBLIC_RUN,
        messages=[{"role": "user", "id": _PUBLIC_MSG, "content": marker}],
    )
    submitted = await client.post(f"/api/conversations/{_THREAD}/ag-ui/runs", json=request)
    assert submitted.status_code == 200, submitted.text
    assert start_message_id(_THREAD, _PUBLIC_RUN, _PUBLIC_MSG) == _LEGACY_ID
    queued = await db.get(ConversationRunInput, UUID(_LEGACY_ID))
    assert queued and queued.input_payload["messages"] == [
        {"role": "user", "id": _LEGACY_ID, "content": marker}
    ]
    graph_id = UUID(_LEGACY_ID)
    prove = partial(is_receipted_input, db, context, _THREAD)
    assert not await prove(graph_id)  # The receipt exists but its queued turn has not run.
    old_run = await _run(db, _THREAD, agent.id, context)
    queued.status, queued.run_id = "claimed", old_run.id
    await db.commit()

    policy = GatePolicy(context.tenant_id, "enforce", prohibit_original=True)
    assert await prove(graph_id)
    for other in (
        replace(context, user_id=uuid4()),
        replace(context, tenant_id=uuid4()),
        replace(context, org_id=uuid4()),
    ):
        assert not await is_receipted_input(db, other, _THREAD, graph_id)
    assert not await is_receipted_input(db, context, uuid4(), graph_id)
    old_run.status = "running"
    await db.flush()
    assert not await prove(graph_id)
    old_run.status = "completed"
    original_request_id = queued.client_request_id
    queued.client_request_id = "unrelated-request"
    await db.flush()
    assert not await prove(graph_id)
    queued.client_request_id = original_request_id
    await db.flush()

    store = InMemorySaver()
    old = build_agent(
        RecordingModel(responses=[AIMessage("Done.", id="old-answer")]),
        [],
        "Be brief.",
        checkpointer=store,
    )
    old_config: RunnableConfig = {
        "configurable": run_configurable(str(_THREAD), old_run.id, context.tenant_id)
    }
    await old.ainvoke(
        {"messages": [HumanMessage(marker, id=_LEGACY_ID)]}, old_config, durability="sync"
    )

    current_run = uuid4()
    saver = ProtectedCheckpointSaver(store, policy, thread_id=str(_THREAD), run_id=str(current_run))
    model = RecordingModel(responses=[AIMessage("Yes.", id="next-answer")])
    with chat_model_build(policy):
        graph = build_agent(model, [], "Be brief.", checkpointer=saver)
    saver.bind_graph(graph)
    config: RunnableConfig = {
        "configurable": run_configurable(str(_THREAD), current_run, context.tenant_id)
    }
    older = {"type": "human", "id": _LEGACY_ID, "content": marker}
    event = stored_protocol_event(
        method="values",
        data={"messages": [older]},
        seq=1,
        run_id=str(current_run),
        thread_id=str(_THREAD),
    )
    with historical_input_scope(prove, tenant_id=context.tenant_id):
        await graph.ainvoke(
            {"messages": [HumanMessage("Continue.", id="next-question")]}, config, durability="sync"
        )
        assert len(model.seen) == 1
        assert any(
            isinstance(m, HumanMessage) and m.id == _LEGACY_ID and m.content == "[이메일]"
            for m in model.seen[0]
        )
        (public,) = await protect_native_fields(event, policy)
        assert public["data"]["messages"] == [{**older, "content": "[이메일]"}]
        assert marker not in json.dumps(public) and marker not in repr(model.seen)
        with pytest.raises(GateRejected) as client_id:
            await inspect_public_run_id(policy, _LEGACY_ID)
        assert client_id.value.reason == GateReason.POLICY_BLOCKED
        locked = replace(
            policy, minimums=(CompanyMinimum("ingress", ("kr",), ("POSTAL_CODE",), "block"),)
        )
        with pytest.raises(GateRejected) as mandatory:
            await checked_history_input_id(locked, _LEGACY_ID, direction="ingress")
        assert mandatory.value.reason == GateReason.POLICY_BLOCKED
        token = set_run_secrets({_LEGACY_ID})
        try:
            with pytest.raises(GateRejected) as private:
                await checked_history_input_id(policy, _LEGACY_ID, direction="egress")
            assert private.value.reason == GateReason.POLICY_BLOCKED
        finally:
            reset_run_secrets(token)

    with pytest.raises(GateRejected) as unproven:
        await checked_history_input_id(policy, _LEGACY_ID, direction="ingress")
    assert unproven.value.reason == GateReason.POLICY_BLOCKED

    receipt = await db.get(AgUiCommandReceipt, (_THREAD, _PUBLIC_RUN))
    assert receipt
    await db.delete(receipt)
    await db.flush()
    assert not await prove(graph_id)
