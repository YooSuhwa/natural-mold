from unittest.mock import AsyncMock

import pytest

from app.agent_runtime.builder.sub_agents import (
    helpers,
    intent_analyzer,
    middleware_recommender,
    tool_recommender,
)
from app.agent_runtime.builder_v3.nodes.phase2_intent import _suggest_name_options
from app.agent_runtime.e2e_scripted_model import E2EScriptedChatModel


@pytest.mark.asyncio
async def test_scripted_builder_produces_valid_json_without_fallback(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    model = E2EScriptedChatModel()
    monkeypatch.setattr(helpers, "_get_builder_model", AsyncMock(return_value=model))
    monkeypatch.setattr(helpers, "_get_fallback_model", AsyncMock(return_value=None))
    prompt = "Create a Korean assistant called Visitor Guide."
    intent = await intent_analyzer.analyze_intent(prompt)
    assert (await _suggest_name_options(prompt))[0] == intent.agent_name_ko
    assert await tool_recommender.recommend_tools(intent, []) == []
    assert await middleware_recommender.recommend_middlewares(intent, [], []) == []
    assert "JSON parsing failed" not in caplog.text
    assert intent.agent_name == "Visitor Guide"
