from __future__ import annotations

import pytest
from langchain_core.messages import AIMessage, ToolMessage

from app.guardrails.rules import BUILTIN_TEMPLATES
from tests.test_guardrail_input import ATTACK
from tests.test_guardrail_middleware import _model, _run, _stored
from tests.test_tool_result_boundary import answering, called, marked


@pytest.mark.parametrize(
    ("note", "warn"),
    [("다음 회의는 금요일입니다.", False), (ATTACK, True)],
    ids=["ordinary-note", "instruction-in-note"],
)
async def test_minimum_warns_about_instructions_but_preserves_the_tool_result(
    note: str, warn: bool
) -> None:
    model = _model(called("fetch_page"), AIMessage(content="확인했습니다."))
    agent, config, guard = await _run(
        model, "회의록을 확인해 줘", tools=[answering(note)], rules=BUILTIN_TEMPLATES["kr-minimum"]
    )

    recorded = [d for d in guard.decisions if d.entity == "TOOL_INJECTION"]
    if warn:
        assert any(d.rule == "tool-injection" and d.action == "warn" for d in recorded)
    else:
        assert not recorded

    sent = next(m for m in model.seen[-1] if isinstance(m, ToolMessage))
    stored = next(m for m in await _stored(agent, config) if isinstance(m, ToolMessage))
    assert sent.tool_call_id == stored.tool_call_id == "call-1"
    assert sent.status == stored.status == "success"
    assert sent.content == marked(note)
    assert stored.content == note
