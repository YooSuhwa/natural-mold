from __future__ import annotations

from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage

from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.tool_call_ids import check_call_ids


@pytest.mark.parametrize(
    ("prompt", "other_tool"),
    [
        ("E2E_GATEWAY_PAIR agent_012abcde agent_89abcdef", "naver_search_local"),
        ("E2E_GATEWAY_LOOKUP north", "task"),
        ("E2E_GATEWAY_HISTORY failed agent_012abcde", "naver_search_local"),
        ("E2E_GATEWAY_INTERNAL canceled", "task"),
        ("E2E_GATEWAY_DAILY http_012abcde http_89abcdef", "http_012abcde"),
    ],
)
async def test_approval_script_requires_all_offered_tools(prompt: str, other_tool: str) -> None:
    model = E2EScriptedChatModel(disable_streaming=True)
    check_call_ids(
        model, GatePolicy(uuid4(), "enforce", prohibit_original=True, surface="web_chat")
    )
    for tools in ([], [{"name": other_tool}]):
        reply = await model.bind_tools(tools).ainvoke(prompt)
        assert isinstance(reply, AIMessage)
        assert not reply.tool_calls, f"Offered {tools} for {prompt}"
