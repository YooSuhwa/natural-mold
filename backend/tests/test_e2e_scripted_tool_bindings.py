from __future__ import annotations

import asyncio
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage

from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.tool_call_ids import check_call_ids


@pytest.mark.parametrize("protected", [False, True])
async def test_only_the_model_offered_the_edit_tool_can_request_it(protected: bool) -> None:
    model = E2EScriptedChatModel(disable_streaming=True)
    if protected:
        check_call_ids(
            model, GatePolicy(uuid4(), "enforce", prohibit_original=True, surface="web_chat")
        )
    editor = model.bind_tools([{"name": "update_system_prompt"}])
    reader = model.bind_tools([{"name": "read_file"}])
    empty = model.bind_tools([])
    prompt = "E2E_ASSISTANT_EDIT:질문에 짧게 답하세요."

    edit, read, unbound, original = await asyncio.gather(
        *(candidate.ainvoke(prompt) for candidate in (editor, reader, empty, model))
    )

    assert isinstance(edit, AIMessage)
    assert [(call["name"], call["args"]) for call in edit.tool_calls] == [
        ("update_system_prompt", {"new_system_prompt": "질문에 짧게 답하세요."})
    ]
    for response in (read, unbound, original):
        assert isinstance(response, AIMessage)
        assert not response.tool_calls


async def test_binding_keeps_the_protected_chats_call_id_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.conversation_gate import tool_call_ids
    from app.conversation_gate.decisions import GateReason, GateRejected

    async def reject_model_ids(_policy: GatePolicy, ident: str, **_kwargs: object) -> None:
        if ident:
            raise GateRejected(GateReason.POLICY_BLOCKED)

    monkeypatch.setattr(tool_call_ids, "inspect_text", reject_model_ids)
    model = E2EScriptedChatModel(disable_streaming=True)
    check_call_ids(
        model, GatePolicy(uuid4(), "enforce", prohibit_original=True, surface="web_chat")
    )
    editor = model.bind_tools([{"name": "update_system_prompt"}])

    result = await editor.ainvoke("E2E_ASSISTANT_EDIT:간단히 답하세요.")

    assert isinstance(result, AIMessage)
    assert result.tool_calls and result.tool_calls[0]["name"] == "update_system_prompt"
    assert (result.tool_calls[0].get("id") or "").startswith("call_")
