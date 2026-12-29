"""Synthetic provider replies run through the installed SDKs with no network access."""

from __future__ import annotations

import json
from contextlib import aclosing

import httpx2
import pytest

from app.exceptions import AppError
from app.llm_gateway import transports
from app.skills.intake import paid, paid_transport
from app.skills.intake.evaluation_send import DIRECT
from tests.skill_intake.send_paths import unrecorded_guard


@pytest.mark.parametrize(
    ("provider", "model", "reason", "accepted"),
    [
        ("anthropic", "claude-sonnet-4-6", "end_turn", True),
        ("anthropic", "claude-sonnet-4-6", "refusal", False),
        ("anthropic", "claude-sonnet-4-6", "max_tokens", False),
        ("anthropic", "claude-sonnet-4-6", "pause_turn", False),
        ("openai", "gpt-4o-mini", "stop", True),
        ("openai", "gpt-4o-mini", "content_filter", False),
        ("openai", "gpt-4o-mini", "length", False),
    ],
)
async def test_only_final_sdk_answers_are_eligible_for_paid_regrading(
    monkeypatch, provider, model, reason, accepted
):
    text = '{"goal_met":'

    async def send(self, request, **kwargs):
        assert json.loads(request.content)["model"] == model
        if provider == "anthropic":
            assert request.url.host == "api.anthropic.com"
            body = {
                "type": "message",
                "role": "assistant",
                "content": [{"type": "text", "text": text}],
                "stop_reason": reason,
                "stop_sequence": None,
                "usage": {"input_tokens": 8, "output_tokens": 4},
            }
        else:
            assert request.url.host == "api.openai.com"
            body = {
                "object": "chat.completion",
                "created": 1,
                "choices": [
                    {
                        "index": 0,
                        "finish_reason": reason,
                        "message": {"role": "assistant", "content": text},
                    }
                ],
                "usage": {"prompt_tokens": 8, "completion_tokens": 4, "total_tokens": 12},
            }
        return httpx2.Response(
            200, request=request, json={"model": model, "id": "synthetic-answer", **body}
        )

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    route = {"provider": provider, "model_name": model, "base_url": DIRECT[provider]}
    opened = transports.chat_model(
        unrecorded_guard(route), max_tokens=paid.OUTPUT_LIMIT, temperature=0
    )
    async with aclosing(opened) as sdk:
        message = await sdk.model.ainvoke([("system", "Grade"), ("human", "Example")])
    usage = message.usage_metadata
    assert usage is not None
    assert usage["input_tokens"] == 8
    if accepted:
        result = paid_transport._final_answer(message)
        assert result.text == text and result.finished
    else:
        with pytest.raises(AppError):
            paid_transport._final_answer(message)


@pytest.mark.parametrize(
    ("status", "detail", "content", "accepted"),
    [
        ("completed", None, {"type": "output_text", "text": "{}", "annotations": []}, True),
        ("completed", None, {"type": "refusal", "refusal": "No"}, False),
        (
            "incomplete",
            {"reason": "max_output_tokens"},
            {"type": "output_text", "text": "{", "annotations": []},
            False,
        ),
    ],
    ids=["finished", "refused", "cut"],
)
async def test_only_finished_responses_api_answers_are_eligible_for_paid_regrading(
    monkeypatch, status, detail, content, accepted
):
    async def send(self, request, **kwargs):
        assert request.url.path == "/v1/responses"
        body = {
            "id": "synthetic-answer",
            "object": "response",
            "created_at": 1,
            "model": "gpt-5.6-sol",
            "status": status,
            "incomplete_details": detail,
            "output": [
                {
                    "id": "msg",
                    "type": "message",
                    "role": "assistant",
                    "status": status,
                    "content": [content],
                }
            ],
            "usage": {
                "input_tokens": 8,
                "input_tokens_details": {"cached_tokens": 0, "cache_write_tokens": 0},
                "output_tokens": 4,
                "output_tokens_details": {"reasoning_tokens": 0},
                "total_tokens": 12,
            },
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
        }
        return httpx2.Response(200, request=request, json=body)

    monkeypatch.setattr(httpx2.AsyncClient, "send", send)
    route = {"provider": "openai", "model_name": "gpt-5.6-sol", "base_url": DIRECT["openai"]}
    opened = transports.chat_model(unrecorded_guard(route), max_tokens=paid.OUTPUT_LIMIT)
    async with aclosing(opened) as sdk:
        message = await sdk.model.ainvoke([("system", "Grade"), ("human", "Example")])
    if accepted:
        result = paid_transport._final_answer(message)
        assert result.text == "{}" and result.finished
    else:
        with pytest.raises(AppError):
            paid_transport._final_answer(message)
