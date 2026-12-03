"""Only the registered approval node can bind one inspected news query to its call."""

from dataclasses import replace
from uuid import uuid4

import pytest
from langgraph.types import Interrupt

from app.approvals.room_native_news_approval import from_native_news_approval
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_news_approval import (
    NEWS_APPROVAL_NODE,
    checked_news_approval,
    checked_news_approval_protocol,
    news_approval_call,
    news_approval_config,
)


def _native(query: str, call_id: str) -> dict:
    call = {"name": "naver_search_news", "args": {"query": query}, "id": call_id}
    config = news_approval_config()
    return {
        "action_requests": [
            {
                "name": call["name"],
                "args": call["args"],
                "description": config["description"](call, {}, None),
            }
        ],
        "review_configs": [
            {"action_name": call["name"], "allowed_decisions": ["approve", "reject"]}
        ],
    }


async def test_exact_query_and_call_are_native_but_journal_approval_has_no_arguments() -> None:
    policy = GatePolicy(uuid4(), "observe", surface="room_text", output_hold="complete")
    query, call_id, task = "local newspaper", "call_1", str(uuid4())
    payload = _native(query, call_id)
    ident = Interrupt.from_ns(value=payload, ns=f"{NEWS_APPROVAL_NODE}:{task}").id
    envelope = {**payload, "interrupt_id": ident}
    slot = from_native_news_approval(ident, envelope, (), payload, task)
    assert slot is not None and slot.task_id == task
    assert await checked_news_approval(policy, payload) == payload
    assert await news_approval_call(policy, payload) == {
        "name": "naver_search_news",
        "args": {"query": query},
        "type": "tool_call",
        "id": call_id,
    }
    assert await checked_news_approval_protocol(
        policy, {"interrupt_id": ident, "namespace": [], "payload": envelope}, namespace=[]
    ) == {"interrupt_id": ident, "namespace": [], "payload": {"type": "approval"}}
    foreign = Interrupt.from_ns(value=payload, ns=f"HumanInTheLoopMiddleware.after_model:{task}").id
    assert (
        from_native_news_approval(foreign, {**payload, "interrupt_id": foreign}, (), payload, task)
        is None
    )
    assert from_native_news_approval(ident, envelope, (), payload, str(uuid4())) is None
    assert from_native_news_approval(ident, envelope, ("child",), payload, task) is None
    assert from_native_news_approval(ident, envelope, (), _native("other", call_id), task) is None
    with pytest.raises(GateRejected):
        await checked_news_approval(replace(policy, mode="enforce"), payload)


@pytest.mark.parametrize(
    "mutation", ["description", "unknown_args", "query_over_limit", "decision", "extra_action"]
)
async def test_unreviewed_fields_or_decisions_are_rejected(mutation: str) -> None:
    policy = GatePolicy(uuid4(), "off", surface="room_text", output_hold="complete")
    payload = _native("news", "call_1")
    action = payload["action_requests"][0]
    if mutation == "description":
        action["description"] += "\nhttps://example.test/private"
    elif mutation == "unknown_args":
        action["args"]["url"] = "https://example.test"
    elif mutation == "query_over_limit":
        action["args"]["query"] = "x" * 201
    elif mutation == "decision":
        payload["review_configs"][0]["allowed_decisions"].append("respond")
    else:
        payload["action_requests"].append(_native("other", "call_2")["action_requests"][0])
    with pytest.raises(GateRejected):
        await checked_news_approval(policy, payload)
