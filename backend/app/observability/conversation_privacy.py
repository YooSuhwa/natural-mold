"""Keep unchecked model payloads out of per-run traces and SDK diagnostics."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import TYPE_CHECKING

from langchain_core.globals import get_debug, get_verbose
from langchain_core.runnables.config import var_child_runnable_config
from langchain_core.tracers.context import run_collector_var, tracing_v2_callback_var
from langsmith import tracing_context

if TYPE_CHECKING:
    from app.agent_runtime.runtime_config import AgentConfig

_private: ContextVar[bool] = ContextVar("private_chat_diagnostics", default=False)


def protect_chat_observability(cfg: AgentConfig, *, source: str) -> bool:
    policy = cfg.conversation_gate
    return (
        policy is not None
        and policy.project_output
        and cfg.run_path in {"chat", "channel"}
        and source != "api"
    )


def private_chat_diagnostics() -> bool:
    return _private.get()


def _allow_sdk_log(record: logging.LogRecord) -> bool:
    return not _private.get()


@contextmanager
def conversation_trace_scope(cfg: AgentConfig, *, source: str) -> Iterator[None]:
    if not protect_chat_observability(cfg, source=source):
        yield
        return

    # LangGraph debug prints graph state directly to stdout; the global switch cannot
    # safely be changed for just one worker task.
    if get_debug() or get_verbose():
        from app.conversation_gate.decisions import GateReason, GateRejected

        raise GateRejected(GateReason.WORKER_INCOMPATIBLE)

    # The provider clients log request options, malformed response chunks and
    # validation exceptions. The graph retry logger interpolates the original error.
    # Logger filters apply to the emitting logger (not its ancestors).
    for name in (
        "openai._base_client",
        "anthropic._base_client",
        "google_genai._api_client",
        "langchain_openai.chat_models.base",
        "langchain_google_genai.chat_models",
        "langchain_core.callbacks.manager",
        "langgraph.pregel._retry",
        "deepagents.middleware.summarization",
    ):
        logging.getLogger(name).addFilter(_allow_sdk_log)

    private = _private.set(True)
    tracer = tracing_v2_callback_var.set(None)
    collector = run_collector_var.set(None)
    # A worker is a new top-level graph. Its caller may already have installed a
    # tracer on an inherited RunnableConfig, independently of the global tracer.
    parent_config = var_child_runnable_config.set(None)
    try:
        # LangSmith's ambient tracer receives raw model deltas before output
        # protection. Moldy's separate counts-only Langfuse and metrics callbacks stay on.
        with tracing_context(enabled=False, parent=False):
            yield
    finally:
        var_child_runnable_config.reset(parent_config)
        run_collector_var.reset(collector)
        tracing_v2_callback_var.reset(tracer)
        _private.reset(private)
