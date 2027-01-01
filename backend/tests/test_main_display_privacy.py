from dataclasses import replace

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from app.agent_runtime.runtime.instructions import with_rule
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.model_middleware import PLACEHOLDER_GUIDANCE
from tests import test_moldy_main_prompt as main
from tests.test_conversation_gate_model import POLICY, _build_agent, _config, _RecordingModel
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured


@pytest.mark.parametrize("action", ["redact", "block"])
@pytest.mark.parametrize("display", ["홍길동", "김민수"])
async def test_dynamic_profile_in_system_guidance(db, main_run, action, display, monkeypatch):
    original = main.with_user_display_name_context

    def append(prompt, user):
        return original(prompt, replace(user, display_name=display))

    monkeypatch.setattr(main, "with_user_display_name_context", append)
    prompt, tools = await main.assembled(db, main_run, "office")
    assert display in prompt
    model = _RecordingModel(
        profile={"max_input_tokens": 128000}, responses=[AIMessage(content="반갑습니다.")]
    )
    graph = _build_agent(
        model,
        tools,
        prompt,
        conversation_gate=replace(POLICY, surface="web_chat", action=action),
        checkpointer=InMemorySaver(),
    )
    state = {"messages": [HumanMessage(id="greeting", content="안녕하세요.")]}
    if action == "block":
        with pytest.raises(GateRejected) as denied:
            await graph.ainvoke(state, _config())
        assert denied.value.reason == GateReason.POLICY_BLOCKED and not model.seen
    else:
        await graph.ainvoke(state, _config())
        assert len(model.seen) == 1 and display not in model.seen[0][0].text
        masked = prompt.replace(display, "[이름]")
        assert model.seen[0][0].text == with_rule(masked, PLACEHOLDER_GUIDANCE)
