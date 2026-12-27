"""Reading a message that a chat without protection saved."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import checked_saved_id
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.runtime_ids import new_model_call_id
from app.conversation_gate.snapshot import protect_snapshot, protect_transcript
from app.guardrails.history import BLOCKED_SLOTS
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.schemas.conversation import MessagesEnvelope

pytestmark = pytest.mark.asyncio

POLICY = GatePolicy(uuid4(), "enforce", surface="web_chat")
PHONE = "deadcafe-abcd-4bad-8fac-a01012345678"
NAMED = "deadcafe-abcd-5bad-8fac-a01012345678"
EMAIL = "fixture.privacy@example.org"


@pytest.mark.parametrize(
    ("value", "tool"),
    [
        (f"lc_run--{PHONE}", False),
        (f"lc_run--{PHONE}-0", False),
        (f"lc_run--{PHONE.replace('-4bad-', '-7bad-')}", False),
        (PHONE, True),
        (PHONE, False),
        (f"msg-{PHONE}", False),
        (f"chatcmpl-{PHONE}", False),
        ("chatcmpl-" + PHONE.replace("-", ""), False),
        ("call_" + PHONE.replace("-", "")[:24], True),
    ],
)
async def test_a_random_id_of_the_server_is_not_read_as_a_phone_number(
    value: str, tool: bool
) -> None:
    assert await checked_saved_id(POLICY, value, direction="egress", tool=tool) == value


@pytest.mark.parametrize(
    ("value", "tool"),
    [
        (NAMED, False),
        (f"msg-{NAMED}", False),
        (f"note-{PHONE}", False),
        ("user-01012345678", False),
        ("chatcmpl-01012345678", False),
        ("chatcmpl-010-1234-5678-abcdefghij", False),
        (f"chatcmpl-{EMAIL}", False),
        (f"lc_run--{NAMED}", False),
        (NAMED, True),
        (f"lc_run--{PHONE}-010-1234-5678", False),
        (f"lc_run--{PHONE.upper()}", False),
        ("resp-010-1234-5678", True),
    ],
)
async def test_any_other_id_is_still_checked(value: str, tool: bool) -> None:
    with pytest.raises(GateRejected) as refused:
        await checked_saved_id(POLICY, value, direction="egress", tool=tool)
    assert refused.value.reason is GateReason.POLICY_BLOCKED


def _call(**args: Any) -> dict[str, Any]:
    return {"id": "call_a", "name": "save_note", "args": args}


async def test_private_text_is_hidden_in_the_call_and_the_provider_copy_is_left_out() -> None:
    copied = {"name": "save_note", "arguments": f'{{"title": "{EMAIL}"}}'}
    saved = AIMessage(
        [
            {"type": "reasoning", "summary": [], "encrypted_content": EMAIL},
            {"type": "text", "text": f"{EMAIL}로 보냅니다."},
            {"type": "function_call", "call_id": "call_a", **copied},
        ],
        id="answer",
        tool_calls=[_call(title=EMAIL)],
        additional_kwargs={"function_call": copied},
    )
    checked = await safe_history_message(POLICY, saved, direction="egress")
    assert isinstance(checked, AIMessage)
    assert checked.tool_calls[0]["id"] == "call_a"
    assert EMAIL not in repr(checked)
    assert saved.additional_kwargs == {"function_call": copied}


@pytest.mark.parametrize(
    "saved",
    [
        AIMessage([{"type": "function_call", "call_id": "call_b", "name": "x", "arguments": "{}"}]),
        AIMessage("", additional_kwargs={"function_call": {"name": "x", "arguments": "{}"}}),
        AIMessage([{"type": "unknown", "text": "x"}]),
        ToolMessage([{"type": "unknown"}], tool_call_id="call_a", name="save_note"),
    ],
    ids=["call-block", "call-field", "unknown-block", "tool-block"],
)
async def test_a_part_that_nothing_accounts_for_is_still_refused(saved: Any) -> None:
    with pytest.raises(GateRejected) as refused:
        await safe_history_message(POLICY, saved, direction="egress")
    assert refused.value.reason is GateReason.UNSUPPORTED_FIELD


async def test_the_chat_screen_opens_with_such_an_id() -> None:
    thread, answer, tool = str(new_model_call_id()), f"lc_run--{PHONE}", PHONE
    call = PHONE.replace("-4bad-", "-4bae-")
    row = {"conversation_id": thread, "created_at": datetime.now(UTC)}
    snapshot = AgUiSnapshot.model_validate(
        {
            "thread_id": thread,
            "messages": [{"id": answer, "role": "assistant", "content": "저장했습니다."}],
            "message_links": [{"message_id": answer}],
        }
    )
    shown = await protect_snapshot(snapshot, POLICY, verified_server_ids={thread})
    assert [m.id for m in shown.messages] == [answer]

    transcript = MessagesEnvelope.model_validate(
        {
            "messages": [
                {
                    **row,
                    "id": tool,
                    "role": "tool",
                    "content": "봄 저장함",
                    "tool_call_id": call,
                    "runtime_message_id": tool,
                },
                {
                    **row,
                    "id": new_model_call_id(),
                    "role": "assistant",
                    "parent_id": tool,
                    "content": "저장했습니다.",
                    "runtime_message_id": answer,
                },
            ]
        }
    )
    for owner, rows in ((True, [tool, answer]), (False, [answer])):
        read = await protect_transcript(
            transcript, POLICY, owner=owner, verified_server_ids={thread}
        )
        assert [m.runtime_message_id for m in read.messages] == rows
        assert str(read.messages[-1].parent_id) == tool


@pytest.mark.parametrize("ident", [f"lc_run--{PHONE}", PHONE])
async def test_a_mark_about_such_a_message_is_kept(ident: str) -> None:
    mark = {"id": ident, "kind": "content", "key": []}
    notice = AIMessage("가렸습니다.", id="notice", response_metadata={BLOCKED_SLOTS: [mark]})
    checked = await safe_history_message(POLICY, notice, direction="egress")
    assert checked.response_metadata[BLOCKED_SLOTS] == [mark]


@pytest.mark.parametrize("ident", ["010-1234-5678", NAMED])
async def test_a_mark_with_any_other_id_is_still_checked(ident: str) -> None:
    mark = {"id": ident, "kind": "content", "key": []}
    notice = AIMessage("가렸습니다.", id="notice", response_metadata={BLOCKED_SLOTS: [mark]})
    with pytest.raises(GateRejected) as refused:
        await safe_history_message(POLICY, notice, direction="egress")
    assert refused.value.reason is GateReason.POLICY_BLOCKED
