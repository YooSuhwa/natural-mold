"""Closed provider output and content-free native events for the reviewed Room news tool."""

from uuid import uuid4

import pytest
from langchain_core.messages import ToolMessage

from app.agent_runtime.runtime.connection_guard_items import refusal
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_control_protocol import (
    RoomControlBinding,
    check_state_slots,
    control_requested,
)
from app.conversation_gate.room_model_tools import checked_room_call, checked_room_tool_message
from app.conversation_gate.room_news_fields import ROOM_NEWS_TOOL
from app.schemas.conversation_gate import GateMode


@pytest.mark.parametrize("mode", ["off", "observe"])
async def test_requester_connection_frame_drops_search_and_credential(mode: GateMode) -> None:
    policy = GatePolicy(uuid4(), mode, surface="room_text")
    credential, slot = str(uuid4()), uuid4().hex
    allowed = RoomControlBinding(frozenset({ROOM_NEWS_TOOL}), credential)
    waiting = {
        "type": "auth_required",
        "items": [
            {
                "resource_type": "tool",
                "resource_name": ROOM_NEWS_TOOL,
                "tool_names": [ROOM_NEWS_TOOL],
                "credential_id": credential,
                "fixable_by": "me",
                "connect": {"kind": "api_key"},
            }
        ],
        "auth_request_id": slot,
        "attempt": 1,
        "reason": "expired",
        "allowed_decisions": ["respond"],
    }
    await check_state_slots(policy, [{"id": slot, "value": waiting}], allowed)
    data = {"interrupt_id": slot, "namespace": [], "payload": {**waiting, "interrupt_id": slot}}
    assert await control_requested(policy, data, [], allowed) == {
        "interrupt_id": slot,
        "namespace": [],
        "payload": {"type": "auth_required"},
    }
    for wrong in (frozenset({ROOM_NEWS_TOOL}), RoomControlBinding(allowed.names, str(uuid4()))):
        with pytest.raises(GateRejected):
            await control_requested(policy, data, [], wrong)
    for changed in (
        {"attempt": True},
        {"auth_request_id": uuid4().hex},
        {"attempt": 2},
        {"query": "private"},
        {"secret": "unexpected"},
    ):
        with pytest.raises(GateRejected):
            await check_state_slots(
                policy, [{"id": slot, "value": {**waiting, **changed}}], allowed
            )


@pytest.mark.parametrize("args", [{"query": "x" * 201}, {"query": "ok", "url": "x"}, {"query": 2}])
async def test_provider_cannot_add_unchecked_news_arguments(args: dict[str, object]) -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    with pytest.raises(GateRejected):
        await checked_room_call(
            policy, {"name": ROOM_NEWS_TOOL, "id": "n1", "args": args}, direction="egress"
        )


@pytest.mark.parametrize("text", ["01", "-1", "１", str(2**63), "1\n", "provider response"])
async def test_only_canonical_provider_counts_can_become_tool_results(text: str) -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    msg = ToolMessage(content=text, name=ROOM_NEWS_TOOL, tool_call_id="n1")
    with pytest.raises(GateRejected):
        await checked_room_tool_message(policy, msg, direction="egress")
    assert (
        await checked_room_tool_message(
            policy, msg.model_copy(update={"content": "7"}), direction="egress"
        )
    ).content == "7"


async def test_only_matching_typed_refusal_enters_model_history() -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text")
    msg = refusal({"name": ROOM_NEWS_TOOL, "id": "n1", "args": {}}, "skipped")
    safe = await checked_room_tool_message(policy, msg, direction="ingress")
    assert safe.artifact is None and safe.status == "error" and safe.content == msg.content
    for update in (
        {"status": "success"},
        {"artifact": {"connection_guard": {"code": "cancelled"}}},
    ):
        with pytest.raises(GateRejected):
            await checked_room_tool_message(
                policy, msg.model_copy(update=update), direction="egress"
            )
