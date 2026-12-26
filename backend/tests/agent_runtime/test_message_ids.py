"""LangChain's automatic message ids are neither a name nor a personal number (message_ids)."""

from __future__ import annotations

from dataclasses import replace
from typing import Any
from uuid import UUID

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from app.agent_runtime.message_ids import is_auto_message_id, is_unnamed, without_auto_prefix
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.history_ids import checked_saved_id
from app.conversation_gate.history_messages import safe_history_message
from app.conversation_gate.ingress import inspect_text, server_random_uuid
from app.conversation_gate.model_messages import safe_message
from app.conversation_gate.policy import GatePolicy

_POLICY = GatePolicy(UUID("feedaabb-abcd-4abc-8fed-abcdefabcdef"), "enforce", surface="web_chat")
_CARD = "71fb2734-0339-4196-80b0-150aa509c700"
_PHONE = "deadcafe-abcd-4bad-8fac-a01012345678"


def test_a_message_built_without_an_id_counts_as_unnamed() -> None:
    assert is_unnamed(HumanMessage("질문").id)


@pytest.mark.parametrize("value", ["lc_run--1", "lc_run-1", "msg_1", _CARD])
def test_given_ids_are_names(value: str) -> None:
    assert not is_auto_message_id(value) and not is_unnamed(value)
    assert without_auto_prefix(value) == value


@pytest.mark.parametrize("value", [None, ""])
def test_no_id_is_not_a_name(value: str | None) -> None:
    assert is_unnamed(value) and not is_auto_message_id(value)


@pytest.mark.parametrize("ident", [_CARD, _PHONE])
@pytest.mark.parametrize("tool", [True, False])
async def test_a_saved_automatic_id_does_not_block_the_chat(ident: str, tool: bool) -> None:
    value = f"lc_{ident}"
    assert await checked_saved_id(_POLICY, value, direction="egress", tool=tool) == value


@pytest.mark.parametrize("ident", [_CARD, _PHONE])
@pytest.mark.parametrize(
    "make",
    [
        lambda i: HumanMessage("안녕하세요", id=i),
        lambda i: AIMessage("안녕하세요", id=i),
        lambda i: SystemMessage("안녕하세요", id=i),
    ],
    ids=["human", "ai", "system"],
)
async def test_a_message_with_an_automatic_id_passes_the_model_check(ident: str, make: Any) -> None:
    message = make(f"lc_{ident}")
    assert (await safe_message(_POLICY, message, direction="egress")).id == message.id


async def test_a_saved_tool_result_keeps_its_automatic_id() -> None:
    message = ToolMessage("결과", id=f"lc_{_CARD}", name="read", tool_call_id="call_abc")
    checked = await safe_history_message(_POLICY, message, direction="egress")
    assert checked.id == message.id


@pytest.mark.parametrize("value", [f"lc_{_CARD}-1", "lc_4111-1111-1111-1111", "lc_010-1234-5678"])
async def test_only_a_whole_uuid_counts_as_automatic(value: str) -> None:
    assert not server_random_uuid(value)
    with pytest.raises(GateRejected):
        await checked_saved_id(_POLICY, value, direction="egress", tool=True)


async def test_an_id_a_client_may_choose_is_still_inspected() -> None:
    with pytest.raises(GateRejected):
        await inspect_text(_POLICY, f"lc_{_CARD}", identifier=True, direction="ingress")


@pytest.mark.parametrize("ident", [_CARD, f"lc_{_PHONE}"], ids=["legacy", "automatic"])
async def test_an_automatic_id_exempts_only_the_id_of_a_failed_tool_result(ident: str) -> None:
    email = "sample@example.org"
    result = ToolMessage(
        f"받는 주소 {email}", id=ident, tool_call_id="call_abc", name="send", status="error"
    )
    checked = await safe_history_message(_POLICY, result, direction="egress")
    assert isinstance(checked, ToolMessage)
    assert (checked.id, checked.tool_call_id, checked.status) == (ident, "call_abc", "error")
    assert email not in checked.text and "[이메일]" in checked.text
    with pytest.raises(GateRejected):
        await safe_history_message(replace(_POLICY, action="block"), result, direction="egress")
    off = await safe_history_message(replace(_POLICY, mode="off"), result, direction="egress")
    assert off.text == result.text and off.id == ident
