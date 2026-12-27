"""Synthetic provider replies run through the installed SDKs with no network access."""

from __future__ import annotations

import json

import httpx
import httpx2
import pytest

from app.agent_runtime.model_factory import clear_model_cache
from app.agent_runtime.run_secrets import get_run_secrets, reset_run_secrets, set_run_secrets
from app.exceptions import AppError
from app.services import system_credential_resolver
from app.skills.intake import paid, paid_transport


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
    async def resolve(*_, **__):
        return system_credential_resolver.ResolvedSystemModel(provider, model, "test-only", None)

    transport = httpx2 if provider == "anthropic" else httpx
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
        return transport.Response(
            200, request=request, json={"model": model, "id": "synthetic-answer", **body}
        )

    monkeypatch.setattr(system_credential_resolver, "resolve_system_model", resolve)
    monkeypatch.setattr(transport.AsyncClient, "send", send)
    plan = {
        "model": model,
        "provider": provider,
        "options": {"grader_model_id": "text_primary"},
        "tenant": "00000000-0000-0000-0000-000000000001",
    }
    previous = set_run_secrets(get_run_secrets())
    clear_model_cache()
    try:
        sdk = await paid.provider(None, plan)
        message = await sdk.ainvoke([("system", "Grade"), ("human", "Example")])
        usage = message.usage_metadata
        assert usage is not None
        assert usage["input_tokens"] == 8
        if accepted:
            result = paid_transport._final_answer(message)
            assert result.text == text and result.finished
        else:
            with pytest.raises(AppError):
                paid_transport._final_answer(message)
    finally:
        clear_model_cache()
        reset_run_secrets(previous)
