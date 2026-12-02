from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.language_models._compat_bridge import chunks_to_events
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk

from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.message_tools import checked_message_tool_calls, checked_tool_block
from app.conversation_gate.policy import CompanyMinimum, GatePolicy

pytestmark = pytest.mark.asyncio


@pytest.fixture
def observe() -> GatePolicy:
    return GatePolicy(tenant_id=uuid4(), mode="observe")


async def test_real_v3_tool_blocks_only_retain_call_identity(observe: GatePolicy) -> None:
    chunks = [
        AIMessageChunk(
            content="",
            tool_call_chunks=[{"name": "lookup", "id": "call_1", "args": '{"q":', "index": 0}],
        ),
        AIMessageChunk(
            content="",
            tool_call_chunks=[{"name": None, "id": None, "args": '"private"}', "index": 0}],
        ),
    ]
    projected = []
    for data in chunks_to_events(iter(ChatGenerationChunk(message=m) for m in chunks)):
        block: Any = data.get("content", data.get("delta"))
        if isinstance(block, Mapping):
            projected.append(
                await checked_tool_block(
                    observe, block, delta=data["event"] == "content-block-delta"
                )
            )
    assert projected == [
        {"type": "tool_call_chunk", "id": "call_1", "name": "lookup"},
        {"type": "tool-call-delta"},
        {"type": "tool-call-delta"},
        {"type": "tool_call", "id": "call_1", "name": "lookup"},
    ]


async def test_server_chunks_and_final_message_calls_discard_args_and_extras(
    observe: GatePolicy,
) -> None:
    assert await checked_tool_block(
        observe, {"type": "server_tool_call_chunk", "extras": {"secret": "private"}}
    ) == {"type": "server_tool_call_chunk"}
    call = {"id": "call_2", "name": "lookup", "args": {"secret": "private"}}
    assert await checked_tool_block(observe, {"type": "server_tool_call", **call}) == {
        "type": "server_tool_call",
        "name": "lookup",
        "id": "call_2",
    }
    assert await checked_message_tool_calls(observe, [call, {**call, "type": "tool_call"}]) == [
        {"name": "lookup", "id": "call_2"}
    ]
    with pytest.raises(GateRejected):
        await checked_message_tool_calls(observe, [call, {**call, "name": "other"}])


@pytest.mark.parametrize(
    "block",
    [
        {"type": "invalid_tool_call", "args": "private"},
        {"type": "tool-call-delta", "args": "private"},
        {"type": "tool_call", "id": None, "name": "lookup"},
        {"type": "tool_call", "id": "call1", "name": ""},
        {"type": "tool_call", "id": "private@example.com", "name": "lookup"},
        {"type": "server_tool_call", "id": "call1", "name": "lookup\nprivate"},
    ],
)
async def test_unknown_or_incomplete_final_call_fails_closed(
    observe: GatePolicy, block: dict[str, Any]
) -> None:
    with pytest.raises(GateRejected) as rejected:
        await checked_tool_block(observe, block)
    assert rejected.value.reason == GateReason.UNSUPPORTED_FIELD


@pytest.mark.parametrize("protected", ["enforce", "minimum"])
async def test_protected_call_fails_before_any_release(observe: GatePolicy, protected: str) -> None:
    policy = (
        replace(observe, mode="enforce")
        if protected == "enforce"
        else replace(observe, minimums=(CompanyMinimum("egress", ("common",), None, "redact"),))
    )
    with pytest.raises(GateRejected):
        await checked_tool_block(policy, {"type": "tool_call_chunk"})
    with pytest.raises(GateRejected):
        await checked_message_tool_calls(policy, [{"name": "lookup", "id": "call1"}])


async def test_registered_secret_is_private_even_in_well_formed_call_identifiers(
    observe: GatePolicy,
) -> None:
    token = set_run_secrets(["privateKey42"])
    try:
        for key in ("id", "name"):
            with pytest.raises(GateRejected) as rejected:
                await checked_tool_block(
                    observe,
                    {"type": "tool_call", "id": "call1", "name": "lookup", key: "x_privateKey42"},
                )
            assert rejected.value.reason == GateReason.POLICY_BLOCKED
    finally:
        reset_run_secrets(token)
