from __future__ import annotations

from typing import Any

import pytest

from app.agent_runtime.runtime_config import AgentConfig
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID


def _cfg(**overrides: Any) -> AgentConfig:
    base: dict[str, Any] = {
        "provider": "openai",
        "model_name": "gpt-4o",
        "api_key": "sk-test",
        "base_url": None,
        "system_prompt": "You are helpful.",
        "tools_config": [],
        "thread_id": "conv-123",
        "agent_id": "agent-123",
        "agent_name": "Support Assistant",
        "user_id": "user-123",
        "model_id": "model-123",
        "checkpoint_id": "checkpoint-123",
    }
    base.update(overrides)
    return AgentConfig(org_context=unit_context(TEST_USER_ID), **base)


def test_langfuse_context_disabled_when_flag_off(monkeypatch) -> None:
    from app.config import settings
    from app.observability.langfuse import build_langfuse_run_context

    monkeypatch.setattr(settings, "langfuse_enabled", False, raising=False)

    ctx = build_langfuse_run_context(
        _cfg(),
        run_id="run-123",
        source="chat",
    )

    assert ctx.enabled is False
    assert ctx.trace is None
    assert ctx.configure_config({"configurable": {"thread_id": "conv-123"}}) == {
        "configurable": {"thread_id": "conv-123"}
    }
    with ctx.activate(input_payload={"messages": ["hi"]}, output_payload=None):
        pass


def _connect(monkeypatch) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "langfuse_enabled", None)
    monkeypatch.setattr(settings, "langfuse_public_key", "pk-lf-test")
    monkeypatch.setattr(settings, "langfuse_secret_key", "sk-lf-test")
    monkeypatch.setattr(settings, "langfuse_base_url", "https://langfuse.local")


def test_langfuse_context_builds_metadata_and_trace_record(monkeypatch) -> None:
    from app.observability import langfuse as langfuse_obs
    from app.observability.langfuse_chat import RunObservations

    _connect(monkeypatch)
    assert langfuse_obs.is_langfuse_enabled() is True
    ctx = langfuse_obs.build_langfuse_run_context(_cfg(), run_id="run-123", source="regenerate")

    assert ctx.enabled is True
    assert ctx.trace is not None and ctx.metadata is not None and ctx.tags is not None
    assert ctx.trace.provider == "langfuse"
    assert ctx.trace.trace_id == "272812a7ae467f0df0b8fba54cea6740"
    assert ctx.trace.trace_url == (
        f"https://langfuse.local/project/moldy/traces/{ctx.trace.trace_id}"
    )
    assert ctx.metadata["langfuse_user_id"] == "user-123"
    assert ctx.metadata["langfuse_session_id"] == "conv-123"
    assert ctx.metadata["moldy_agent_id"] == "agent-123"
    assert ctx.metadata["moldy_agent_name"] == "Support Assistant"
    assert ctx.metadata["moldy_run_id"] == "run-123"
    assert ctx.metadata["moldy_source"] == "regenerate"
    assert "agent:agent-123" in ctx.tags

    config = ctx.configure_config({"configurable": {"thread_id": "conv-123"}, "tags": ["mine"]})
    assert config["configurable"] == {"thread_id": "conv-123"}
    assert isinstance(config["callbacks"][0], RunObservations)
    assert config["callbacks"][0].trace.trace_id == ctx.trace.trace_id
    assert config["metadata"]["moldy_conversation_id"] == "conv-123"
    assert config["metadata"]["moldy_agent_name"] == "Support Assistant"
    assert "agent:agent-123" in config["tags"]
    assert config["tags"][0] == "mine" and "source:regenerate" in config["tags"]


def test_langfuse_context_init_failure_is_noop(monkeypatch) -> None:
    from app.observability import langfuse as langfuse_obs

    _connect(monkeypatch)
    monkeypatch.setattr(langfuse_obs, "trace_attributes", lambda *_: 1 / 0)
    ctx = langfuse_obs.build_langfuse_run_context(_cfg(), run_id="run-123", source="chat")
    assert ctx.enabled is False
    assert ctx.trace is None


_INJECTED_SECRET = "tok-live-9f3c2b1a7e6d5c4b3a2f1e0d"


def _enable_redaction(monkeypatch) -> None:
    from app.config import settings

    monkeypatch.setattr(settings, "langfuse_capture_input_output", True, raising=False)
    monkeypatch.setattr(settings, "langfuse_redaction_enabled", True, raising=False)


def test_redact_payload_masks_run_secret_when_contextvar_set(monkeypatch) -> None:
    from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
    from app.observability.langfuse import redact_payload

    _enable_redaction(monkeypatch)

    token = set_run_secrets({_INJECTED_SECRET})
    try:
        masked = redact_payload(f"Authorization header carried {_INJECTED_SECRET} downstream")
    finally:
        reset_run_secrets(token)

    assert _INJECTED_SECRET not in masked
    assert "[redacted]" in masked


def test_redact_payload_masks_run_secret_in_nested_payload(monkeypatch) -> None:
    from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
    from app.observability.langfuse import redact_payload

    _enable_redaction(monkeypatch)

    payload = {
        "tool_calls": [
            {"args": {"note": f"calls api with {_INJECTED_SECRET}"}},
        ],
        "api_key": _INJECTED_SECRET,
    }

    token = set_run_secrets({_INJECTED_SECRET})
    try:
        out = redact_payload(payload)
    finally:
        reset_run_secrets(token)

    assert out["tool_calls"][0]["args"]["note"] == "calls api with [redacted]"
    assert out["api_key"] == "[redacted]"
    assert _INJECTED_SECRET not in str(out)


def test_redact_payload_keeps_existing_heuristics_alongside_value_mask(monkeypatch) -> None:
    from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
    from app.observability.langfuse import redact_payload

    _enable_redaction(monkeypatch)

    text = f"used {_INJECTED_SECRET} then sk-ABCDEFGHIJKL01234567"

    token = set_run_secrets({_INJECTED_SECRET})
    try:
        masked = redact_payload(text)
    finally:
        reset_run_secrets(token)

    assert _INJECTED_SECRET not in masked
    assert "sk-ABCDEFGHIJKL01234567" not in masked
    assert masked.count("[redacted]") == 2


def test_redact_payload_noop_without_run_secrets(monkeypatch) -> None:
    """No active run (ContextVar unset) → only the legacy heuristics run."""

    from app.observability.langfuse import redact_payload

    _enable_redaction(monkeypatch)

    plain = "harmless conversation text with no secrets"
    assert redact_payload(plain) == plain
    assert redact_payload(_INJECTED_SECRET) == _INJECTED_SECRET


def test_redact_payload_unchanged_when_redaction_disabled(monkeypatch) -> None:
    """Operator opt-out (``langfuse_redaction_enabled=False``) stays verbatim."""

    from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
    from app.config import settings
    from app.observability.langfuse import redact_payload

    monkeypatch.setattr(settings, "langfuse_capture_input_output", True, raising=False)
    monkeypatch.setattr(settings, "langfuse_redaction_enabled", False, raising=False)

    token = set_run_secrets({_INJECTED_SECRET})
    try:
        text = f"verbatim {_INJECTED_SECRET}"
        assert redact_payload(text) == text
    finally:
        reset_run_secrets(token)


def test_redact_payload_capture_disabled_path_unchanged(monkeypatch) -> None:
    """``capture_input_output=False`` fully redacts strings regardless of run."""

    from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
    from app.config import settings
    from app.observability.langfuse import redact_payload

    monkeypatch.setattr(settings, "langfuse_capture_input_output", False, raising=False)

    token = set_run_secrets({_INJECTED_SECRET})
    try:
        assert redact_payload(f"text {_INJECTED_SECRET}") == "[redacted]"
        out = redact_payload({"input": _INJECTED_SECRET, "other": _INJECTED_SECRET})
        assert out == {"input": "[redacted]", "other": "[redacted]"}
    finally:
        reset_run_secrets(token)


@pytest.mark.parametrize("mode", ["enforce", "observe"])
async def test_gated_chat_suppresses_ambient_graph_traces_and_provider_bodies(caplog, mode) -> None:
    import asyncio
    import logging
    from unittest.mock import Mock

    from langchain_core.runnables import RunnableLambda
    from langchain_core.runnables.config import var_child_runnable_config
    from langchain_core.tracers.context import collect_runs, tracing_v2_callback_var
    from langsmith import tracing_context
    from langsmith.utils import tracing_is_enabled

    from app.conversation_gate.policy import CompanyMinimum, GatePolicy
    from app.observability.conversation_privacy import conversation_trace_scope

    cfg = _cfg()
    locked_rule = CompanyMinimum("egress", ("common",), ("EMAIL",), "block")
    cfg.conversation_gate = GatePolicy(cfg.org_context.tenant_id, mode, minimums=(locked_rule,))
    sdk = logging.getLogger("openai._base_client")
    entered, resume = asyncio.Event(), asyncio.Event()
    private_body = "model-only-private@example.test"

    async def protected_chat() -> None:
        with conversation_trace_scope(cfg, source="chat"):
            assert tracing_is_enabled() is False
            assert tracing_v2_callback_var.get() is None
            assert var_child_runnable_config.get() is None
            assert await RunnableLambda(str).ainvoke(private_body) == private_body
            sdk.debug("Request options: %s", private_body)
            entered.set()
            await resume.wait()

    ambient_tracer = Mock()
    tracer = tracing_v2_callback_var.set(ambient_tracer)
    parent_config = var_child_runnable_config.set({"callbacks": [ambient_tracer]})
    try:
        with (
            caplog.at_level(logging.DEBUG, logger=sdk.name),
            tracing_context(enabled=True),
            collect_runs() as collector,
        ):
            task = asyncio.create_task(protected_chat())
            try:
                await asyncio.wait_for(entered.wait(), timeout=5)
                with conversation_trace_scope(cfg, source="api"):
                    assert tracing_is_enabled() is True
                    assert tracing_v2_callback_var.get() is ambient_tracer
                    assert var_child_runnable_config.get() == {"callbacks": [ambient_tracer]}
                    sdk.debug("ordinary API diagnostic")
            finally:
                resume.set()
                await task
            assert collector.traced_runs == []
    finally:
        var_child_runnable_config.reset(parent_config)
        tracing_v2_callback_var.reset(tracer)
    assert "ordinary API diagnostic" in caplog.text
    assert private_body not in caplog.text


def test_gated_chat_keeps_free_text_labels_out_of_trace_metadata() -> None:
    from app.conversation_gate.policy import GatePolicy
    from app.observability.langfuse_metadata import _metadata_for_run

    marker = "private-label@example.test"
    cfg = _cfg(agent_name=marker, model_id=marker)
    cfg.conversation_gate = GatePolicy(cfg.org_context.tenant_id, "enforce")
    metadata = _metadata_for_run(cfg, run_id="run-123", source="chat")
    assert marker not in str(metadata)
    assert metadata["moldy_conversation_id"] == cfg.thread_id
    assert _metadata_for_run(cfg, run_id="run-123", source="api")["moldy_agent_name"] == marker


def test_gated_chat_rejects_process_wide_graph_debug_before_execution(monkeypatch) -> None:
    from app.conversation_gate.decisions import GateReason, GateRejected
    from app.conversation_gate.policy import GatePolicy
    from app.observability import conversation_privacy

    cfg = _cfg()
    cfg.conversation_gate = GatePolicy(cfg.org_context.tenant_id, "enforce")
    monkeypatch.setattr(conversation_privacy, "get_debug", lambda: True)
    with (
        pytest.raises(GateRejected) as caught,
        conversation_privacy.conversation_trace_scope(cfg, source="chat"),
    ):
        pytest.fail("graph debug must be rejected before it prints any state")
    assert caught.value.reason == GateReason.WORKER_INCOMPATIBLE
    cfg.conversation_gate = GatePolicy(cfg.org_context.tenant_id, "off")
    with conversation_privacy.conversation_trace_scope(cfg, source="chat"):
        assert not conversation_privacy.private_chat_diagnostics()
