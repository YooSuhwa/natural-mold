from uuid import UUID, uuid4

import pytest
from langchain_core.messages import HumanMessage

from app.agent_runtime.event_names import RUN_STEER
from app.agent_runtime.protocol_events import stored_custom_protocol_event
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.model_messages import safe_message
from app.conversation_gate.native_delivery import NativeOutputGate
from app.conversation_gate.policy import GatePolicy
from app.schemas.conversation_graph_input import (
    CHECKPOINT_BLOCK_MARKER,
    STEER_INPUT_MARKER,
    STEER_POSITION,
)


@pytest.mark.parametrize("status", ["pending", "applied", "held", "needs_review"])
async def test_only_body_free_server_receipts_reach_the_protected_stream(status: str) -> None:
    cid, run, sid = str(uuid4()), str(uuid4()), str(uuid4())
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    gate = NativeOutputGate(policy, run_id=run, thread_id=cid)
    payload = {"conversation_id": cid, "run_id": run, "steer_id": sid, "status": status}
    event = stored_custom_protocol_event(
        run_id=run,
        thread_id=cid,
        seq=2,
        name=RUN_STEER,
        payload=payload,
        event_id=f"{sid}:steer:{status}",
    )
    assert await gate.project(event) == [event]
    for extra in [
        {"text": "hidden"},
        {"status": "unknown"},
        {"run_id": str(uuid4())},
        {"steer_id": str(uuid4())},
    ]:
        with pytest.raises(GateRejected):
            await gate.project(
                {**event, "data": {"name": RUN_STEER, "payload": {**payload, **extra}}}
            )


def _steer_message(message_id: str) -> HumanMessage:
    return HumanMessage(
        content="text@example.invalid",
        id=message_id,
        response_metadata={
            STEER_INPUT_MARKER: True,
            STEER_POSITION: {"offset": 0, "message_id": None},
        },
    )


async def test_protected_history_rechecks_steer_text_without_forwarding_position_metadata() -> None:
    from app.agent_runtime.chat_steer_model_delivery import steer_message_id
    from app.conversation_gate.runtime_ids import new_web_steer_id

    message = _steer_message(steer_message_id(new_web_steer_id()))
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    checked = await safe_message(policy, message, direction="ingress")
    assert checked.content == "[이메일]"
    assert STEER_POSITION not in checked.response_metadata
    with pytest.raises(GateRejected):
        await safe_message(policy, message, direction="ingress", server_metadata=False)
    message.response_metadata[CHECKPOINT_BLOCK_MARKER] = [["rule", "SECRET"]]
    with pytest.raises(GateRejected):
        await safe_message(policy, message, direction="ingress")


async def test_ambiguous_steer_history_id_requires_a_matching_web_receipt() -> None:
    from app.conversation_gate.history_ids import historical_input_scope

    ident = UUID("2a202677-a493-575b-a734-1412ed5a14bf")
    message = _steer_message(str(ident))
    policy = GatePolicy(uuid4(), "enforce", surface="web_chat")
    with pytest.raises(GateRejected) as denied:
        await safe_message(policy, message, direction="ingress")
    assert denied.value.reason == GateReason.POLICY_BLOCKED

    verified: list[UUID] = []

    async def prove(value: UUID) -> bool:
        verified.append(value)
        return value == ident

    with historical_input_scope(prove, tenant_id=policy.tenant_id):
        checked = await safe_message(policy, message, direction="ingress")
    assert verified == [ident]
    assert checked.id == str(ident)
    assert checked.content == "[이메일]"
    assert STEER_POSITION not in checked.response_metadata


def test_checkpoint_rejects_unbound_duplicate_and_body_bearing_receipts() -> None:
    from app.conversation_gate.checkpoint import _checked_steer_receipt

    run, sid = str(uuid4()), str(uuid4())
    value = {"run_id": run, "staged": {sid: "a" * 64}, "ids": []}
    assert _checked_steer_receipt(value, run) == value
    for extra in (
        {"ids": [sid]},
        {"staged": {sid: "text"}},
        {"run_id": str(uuid4())},
        {"text": "hidden"},
        {"ids": [sid, sid], "staged": {}},
    ):
        with pytest.raises(GateRejected):
            _checked_steer_receipt({**value, **extra}, run)
