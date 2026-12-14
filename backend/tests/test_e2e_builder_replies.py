import json
import logging
from typing import Any
from unittest.mock import AsyncMock

import pytest
from langchain_core.messages import AIMessage

from app.agent_runtime.builder.sub_agents import (
    helpers,
    intent_analyzer,
    middleware_recommender,
    prompt_generator,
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
    invoke = helpers._invoke_with_api_retry
    replies: list[str] = []

    async def record(*args: Any, **kwargs: Any) -> AIMessage:
        reply = await invoke(*args, **kwargs)
        assert isinstance(reply, AIMessage) and isinstance(reply.content, str)
        replies.append(reply.content)
        return reply

    monkeypatch.setattr(helpers, "_invoke_with_api_retry", record)
    assert await tool_recommender.recommend_tools(intent, []) == []
    assert [json.loads(raw) for raw in replies] == [[]]
    replies.clear()
    assert await middleware_recommender.recommend_middlewares(intent, [], []) == []
    assert [json.loads(raw) for raw in replies] == [[]]
    replies.clear()
    generated = await prompt_generator.generate_system_prompt(intent, [], [])
    assert replies == [generated]
    assert len(generated) >= 1500
    assert prompt_generator._has_required_sections(generated)
    assert "JSON parsing failed" not in caplog.text
    assert not [
        record
        for record in caplog.records
        if record.name
        in {tool_recommender.__name__, middleware_recommender.__name__, helpers.__name__}
        and record.levelno >= logging.WARNING
    ]
    assert intent.agent_name == "Visitor Guide"
