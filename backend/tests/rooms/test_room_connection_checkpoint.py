"""Only the selected connection and its own graph task may issue a Room wait."""

from uuid import uuid4

import pytest
from langchain_core.messages import ToolMessage
from langgraph.checkpoint.serde.types import RESUME
from langgraph.types import Interrupt

from app.agent_runtime.runtime.connection_guard_items import refusal
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_connection_checkpoint import (
    NEWS_APPROVAL_PATH,
    RoomNewsBinding,
    check_news_result_source,
    checked_news_channel,
    checked_room_connection_slot,
)
from app.conversation_gate.room_news_fields import ROOM_NEWS_TOOL
from app.conversation_gate.room_question_checkpoint import QUESTION_TASK_PATH


def test_retry_uses_next_native_slot_of_same_task_and_personal_credential() -> None:
    policy = GatePolicy(uuid4(), "observe", surface="room_text")
    credential = str(uuid4())
    task = str(uuid4())
    node = "HumanInTheLoopMiddleware.after_model"
    namespace = f"{node}:{task}"
    first = Interrupt.from_ns(None, namespace).id
    current = Interrupt.from_ns(None, f"{namespace}|1").id
    item = {
        "resource_type": "tool",
        "resource_name": ROOM_NEWS_TOOL,
        "tool_names": [ROOM_NEWS_TOOL],
        "credential_id": credential,
        "fixable_by": "me",
        "connect": {"kind": "api_key"},
    }
    payload = {
        "type": "auth_required",
        "reason": "expired",
        "items": [item],
        "allowed_decisions": ["respond"],
        "attempt": 2,
        "auth_request_id": first,
    }
    slot = Interrupt(value=payload, id=current)
    assert (
        checked_room_connection_slot(
            policy, slot, credential_id=credential, guard_node=node, task_id=task
        )
        == payload
    )
    for changed in (
        Interrupt(value=payload, id=first),
        Interrupt(value={**payload, "auth_request_id": current}, id=current),
        Interrupt(
            value={**payload, "items": [{**item, "credential_id": str(uuid4())}]}, id=current
        ),
        Interrupt(value={**payload, "items": [{**item, "fixable_by": "owner"}]}, id=current),
        Interrupt(value={**payload, "items": [{**item, "connect": {"kind": "oauth"}}]}, id=current),
        Interrupt(value={**payload, "reconnect_url": "https://example.test/"}, id=current),
    ):
        with pytest.raises(GateRejected):
            checked_room_connection_slot(
                policy, changed, credential_id=credential, guard_node=node, task_id=task
            )
    for wrong_node, wrong_task in (
        (node, str(uuid4())),
        ("ConnectionGuardMiddleware.after_model", task),
    ):
        with pytest.raises(GateRejected):
            checked_room_connection_slot(
                policy, slot, credential_id=credential, guard_node=wrong_node, task_id=wrong_task
            )


async def test_only_current_closed_answers_can_replay_across_a_second_attempt() -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    binding = RoomNewsBinding(
        str(uuid4()), str(policy.tenant_id), "HumanInTheLoopMiddleware.after_model"
    )

    def answer(action: str, attempt: int) -> dict:
        return {"decisions": [{"type": "respond", "message": action, "attempt": attempt}]}

    answers = [answer("retry", 1), answer("skip", 2)]
    assert (
        await checked_news_channel(policy, RESUME, answers, binding, task_id=str(uuid4()))
        == answers
    )
    for invalid in (
        [answer("retry", 2)],
        [answer("skip", 1), answer("retry", 2)],
        [answer("retry", 1), answer("cancel", 3)],
        [answer("a private message", 1)],
        [{"decisions": [{"type": "respond", "message": "retry"}]}],
    ):
        with pytest.raises(GateRejected):
            await checked_news_channel(policy, RESUME, invalid, binding, task_id=str(uuid4()))


def test_only_native_guard_can_store_skip_and_only_native_tool_can_store_count() -> None:
    binding = RoomNewsBinding(str(uuid4()), str(uuid4()), "HumanInTheLoopMiddleware.after_model")
    skipped = refusal({"name": ROOM_NEWS_TOOL, "id": "call_1", "args": {}}, "skipped")
    count = ToolMessage(content="7", tool_call_id="call_1", name=ROOM_NEWS_TOOL)
    check_news_result_source([skipped], binding.guard_path, binding)
    check_news_result_source([count], QUESTION_TASK_PATH, binding)
    for result, path in (
        (skipped, NEWS_APPROVAL_PATH),
        (skipped, QUESTION_TASK_PATH),
        (count, binding.guard_path),
    ):
        with pytest.raises(GateRejected):
            check_news_result_source([result], path, binding)
