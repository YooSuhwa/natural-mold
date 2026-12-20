from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage, HumanMessage

from tests.test_conversation_gate_model import POLICY, _build_agent, _config, _RecordingModel
from tests.test_tool_manifest_p17 import _block, _cfg, _prepare, _running_run, _web_search
from tests.test_tool_manifest_p17 import _runtime as _runtime


@pytest.mark.parametrize("case", ["manifest", "held"])
@pytest.mark.parametrize("action", ["block", "redact"])
async def test_runtime_guidance(db, monkeypatch, case, action):
    cid, aid, fence = await _running_run("Fixture")
    cfg = _cfg(cid, aid, [_web_search()] if case == "manifest" else [], system_prompt="Fixture")
    if case == "held":
        cfg.agent_skills = [{"name": "example", "slug": "example"}]
        fence = replace(fence, contract_version=1, skill_policy_mode="enforce")
        monkeypatch.setattr("app.skills.intake.evidence.guard_runtime", AsyncMock())
        monkeypatch.setattr(
            "app.marketplace.skill_execution_profiles.checked_mounts", AsyncMock(return_value=[])
        )
    built = await _prepare(monkeypatch, cfg, fence)
    if case == "manifest":
        block = _block(built.system_prompt)
        assert block and "web_search" in block
    else:
        block = next(line for line in built.system_prompt.splitlines() if "일부 스킬" in line)
        assert "검사" in block
    model = _RecordingModel(
        profile={"max_input_tokens": 128000}, responses=[AIMessage(content="done")]
    )
    graph = _build_agent(
        model, [], block, conversation_gate=replace(POLICY, surface="web_chat", action=action)
    )
    await graph.ainvoke(
        {"messages": [HumanMessage(id="greeting", content="안녕하세요.")]}, _config()
    )
    assert len(model.seen) == 1 and block in model.seen[0][0].text
