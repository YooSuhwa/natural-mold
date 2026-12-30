"""Shared prepare + hook + Langfuse body for the LangGraph v3 stream runner.

Collaborators patched on ``langgraph_agent_stream_runner`` are resolved at
call time. ``_stream_langgraph_body`` is shared with the opt-in prepared-lease
variant in ``langgraph_prepared_stream`` (Task 10 I19).
"""

from __future__ import annotations

import asyncio
import time
import uuid as _uuid
from collections.abc import AsyncGenerator, Sequence
from contextlib import nullcontext
from typing import Any

from langchain_core.messages import BaseMessage, HumanMessage
from langgraph.types import Command, Overwrite

from app.agent_runtime.agent_stream_facade_bindings import langgraph_attr
from app.agent_runtime.message_utils import RuntimeMessage
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.agent_runtime.run_recovery_checkpoint import (
    RECOVER_GRAPH_HEAD,
    bind_recoverable_input,
    bind_recoverable_state_input,
    verified_resume_config,
)
from app.agent_runtime.run_start_events import excluded_capabilities_of
from app.agent_runtime.runtime_config import (
    AgentConfig,
    AssistantGraphConfig,
    BuilderGraphConfig,
    WorkflowEditGraphConfig,
)
from app.agent_runtime.spend_callback import capture_spend
from app.agent_runtime.streaming import StreamErrorRecord
from app.chat_recovery.admitted_resume import matches_resume
from app.chat_recovery.fence import current_run_fence
from app.conversation_gate.egress import execution_output_policy
from app.conversation_gate.room_resume import verify_room_graph_command
from app.guardrails.checkpoint_input import protect_checkpoint_input
from app.llm_gateway.lifetime import model_lifetime
from app.observability.langfuse import LangfuseTraceRecord
from app.observability.langfuse_context import run_failed

_USE_PREPPED_LC_MESSAGES: Any = object()


async def _run_langgraph_agent_stream(
    cfg: AgentConfig,
    *,
    messages_history: Sequence[RuntimeMessage],
    stream_input: Any,
    trace_sink: list[dict[str, Any]] | None = None,
    msg_id_sink: list[str] | None = None,
    error_sink: list[StreamErrorRecord] | None = None,
    broker: Any | None = None,
    persist_callback: Any | None = None,
    run_id: str | None = None,
    artifact_recorder: Any | None = None,
    moldy_source: str = "chat",
    langfuse_sink: list[LangfuseTraceRecord] | None = None,
    run_metrics: RunMetricsAccumulator | None = None,
) -> AsyncGenerator[str, None]:
    effective_run_id = run_id or str(_uuid.uuid4())
    async with model_lifetime():
        secret_token = langgraph_attr("set_run_secrets")(cfg.secret_values)
        try:
            async for chunk in langgraph_attr("_stream_langgraph_with_secrets")(
                cfg,
                messages_history=messages_history,
                stream_input=stream_input,
                trace_sink=trace_sink,
                msg_id_sink=msg_id_sink,
                error_sink=error_sink,
                broker=broker,
                persist_callback=persist_callback,
                run_id=effective_run_id,
                artifact_recorder=artifact_recorder,
                moldy_source=moldy_source,
                langfuse_sink=langfuse_sink,
                run_metrics=run_metrics,
            ):
                yield chunk
        finally:
            langgraph_attr("reset_run_secrets")(secret_token)


async def _stream_langgraph_with_secrets(
    cfg: AgentConfig,
    *,
    messages_history: Sequence[RuntimeMessage],
    stream_input: Any,
    trace_sink: list[dict[str, Any]] | None = None,
    msg_id_sink: list[str] | None = None,
    error_sink: list[StreamErrorRecord] | None = None,
    broker: Any | None = None,
    persist_callback: Any | None = None,
    run_id: str | None = None,
    artifact_recorder: Any | None = None,
    moldy_source: str = "chat",
    langfuse_sink: list[LangfuseTraceRecord] | None = None,
    run_metrics: RunMetricsAccumulator | None = None,
) -> AsyncGenerator[str, None]:
    """Inner body — runs with the run-scoped secret ContextVar already set.

    Split out of ``_run_langgraph_agent_stream`` so the set/reset can wrap
    prepare + the full stream without nesting the existing hook / langfuse
    try/finally inside an extra indentation level (mirrors
    ``agent_stream_runner._stream_with_secrets``).
    """

    agent, lc_messages, config = await langgraph_attr("_prepare_agent")(
        cfg,
        messages_history=messages_history,
        is_trigger_mode=False,
        run_id=run_id,
    )
    fence = current_run_fence()
    if stream_input is RECOVER_GRAPH_HEAD:
        config = await verified_resume_config(agent, config, cfg, run_id)
        actual_input = None
    elif stream_input is _USE_PREPPED_LC_MESSAGES:
        bind_recoverable_input(lc_messages, run_id)
        actual_input = lc_messages or None
    elif (
        (
            moldy_source in {"edit", "regenerate"}
            and fence is not None
            and fence.contract_version == 1
            and fence.fork_source == moldy_source
            and isinstance(cfg, AgentConfig)
            and cfg.room_execution is None
            and fence.matches_thread(cfg, run_id)
            and isinstance(stream_input, dict)
            and set(stream_input) == {"messages"}
            and isinstance(stream_input["messages"], Overwrite)
            and isinstance(history := stream_input["messages"].value, list)
            and all(isinstance(message, BaseMessage) for message in history)
            and any(isinstance(message, HumanMessage) for message in history)
        )
        or isinstance(stream_input, Command)
        and (
            isinstance(cfg, BuilderGraphConfig | AssistantGraphConfig)
            or (
                moldy_source == "resume"
                and cfg.room_execution is None
                and matches_resume(cfg, run_id, stream_input)
                and fence is not None
                and fence.contract_version == 1
                and fence.resume_parent is not None
                and fence.matches_chat_resume(cfg, run_id)
                and stream_input.resume is not None
                and stream_input.update is None
                and not stream_input.goto
            )
            or (
                moldy_source == "resume"
                and cfg.room_execution is not None
                and str(cfg.room_execution.run_id) == run_id
            )
        )
    ):
        actual_input = stream_input
    elif isinstance(cfg, WorkflowEditGraphConfig):
        if (
            not isinstance(stream_input, dict)
            or type(stream_input.get("workflow_revision")) is not int
        ):
            raise ValueError("Workflow edit has no admitted draft revision")
        actual_input = await bind_recoverable_state_input(
            {"messages": stream_input.get("messages")}, run_id, agent, config
        )
        actual_input["workflow_revision"] = stream_input["workflow_revision"]
    else:
        actual_input = await bind_recoverable_state_input(stream_input, run_id, agent, config)
    if isinstance(cfg, BuilderGraphConfig):
        from app.agent_runtime.builder_v3.conversation_input import builder_graph_input

        actual_input = await builder_graph_input(cfg, agent, config, actual_input)
    async for chunk in _stream_langgraph_body(
        cfg,
        agent=agent,
        actual_input=actual_input,
        config=config,
        trace_sink=trace_sink,
        msg_id_sink=msg_id_sink,
        error_sink=error_sink,
        broker=broker,
        persist_callback=persist_callback,
        run_id=run_id,
        artifact_recorder=artifact_recorder,
        moldy_source=moldy_source,
        langfuse_sink=langfuse_sink,
        run_metrics=run_metrics,
    ):
        yield chunk


async def _stream_langgraph_body(
    cfg: AgentConfig,
    *,
    agent: Any,
    actual_input: Any,
    config: dict[str, Any],
    trace_sink: list[dict[str, Any]] | None,
    msg_id_sink: list[str] | None,
    error_sink: list[StreamErrorRecord] | None,
    broker: Any | None,
    persist_callback: Any | None,
    run_id: str | None,
    artifact_recorder: Any | None,
    moldy_source: str,
    langfuse_sink: list[LangfuseTraceRecord] | None,
    run_metrics: RunMetricsAccumulator | None,
    hooks_enabled: bool = True,
    usage_sink: dict[str, Any] | None = None,
) -> AsyncGenerator[str, None]:
    """Post-preparation body shared by the legacy and prepared-lease paths.

    ``usage_sink`` lets a prepared caller read the captured usage after the
    stream (it books spend/audit outside the graph; hooks stay disabled).
    """

    verify_room_graph_command(cfg, moldy_source, run_id, actual_input)
    output_policy = execution_output_policy(cfg, moldy_source)
    langgraph_attr("_append_run_message_id")(msg_id_sink, run_id)

    actual_input = await protect_checkpoint_input(cfg, actual_input, run_id)
    langfuse_ctx = langgraph_attr("build_langfuse_run_context")(
        cfg,
        run_id=run_id,
        source=moldy_source,
    )
    config = langfuse_ctx.configure_config(config)
    usage_sink = {} if usage_sink is None else usage_sink
    ctx = langgraph_attr("_hook_ctx_for_agent")(cfg) if hooks_enabled else None
    config = capture_spend(config, cfg, usage_sink, run_metrics, ctx=ctx)
    if run_metrics is not None:
        config = langgraph_attr("configure_run_metrics_callback")(config, run_metrics)
    if langfuse_sink is not None and langfuse_ctx.trace is not None:
        langfuse_sink.append(langfuse_ctx.trace)

    if ctx is not None:
        await langgraph_attr("hooks").run_pre(ctx)
    started = time.monotonic()
    stream_errors = error_sink if error_sink is not None else []
    protocol_trace = trace_sink if trace_sink is not None else []

    activate = getattr(langfuse_ctx, "activate", None)
    activation: Any = (
        activate(input_payload=actual_input, output_payload=None)
        if callable(activate)
        else nullcontext()
    )
    try:
        with activation:
            steer_receipts = None
            if cfg.steer_store is not None:
                steer_receipts = cfg.steer_store.receipt_feed(
                    cfg.org_context,
                    cfg.thread_id,
                    run_id,
                    source=moldy_source,
                    profile=cfg.runtime_profile,
                )
            input_rate, output_rate = cfg.stream_token_rates
            async for chunk in langgraph_attr("stream_agent_response_langgraph")(
                agent,
                actual_input,
                config,
                trace_sink=protocol_trace,
                cost_per_input_token=input_rate,
                cost_per_output_token=output_rate,
                usage_sink=usage_sink,
                msg_id_sink=msg_id_sink,
                error_sink=stream_errors,
                broker=broker,
                persist_callback=persist_callback,
                run_id=run_id,
                artifact_recorder=artifact_recorder,
                subagent_display_names=cfg.subagent_display_names,
                recalled_memories=cfg.recalled_memories,
                skill_draft_brief=cfg.skill_draft_brief,
                excluded_capabilities=excluded_capabilities_of(cfg),
                session_consent_tools=cfg.skill_builder_consent_offer_tools,
                steer_receipts=steer_receipts,
                run_metrics=run_metrics,
                **({"output_policy": output_policy} if output_policy is not None else {}),
                **({"room_controls_enabled": True} if cfg.room_controls_enabled else {}),
            ):
                yield chunk
            if stream_errors:
                run_failed(stream_errors[0].error)
    except asyncio.CancelledError:
        if ctx is not None and usage_sink:
            await langgraph_attr("hooks").run_post(
                ctx,
                langgraph_attr("_hook_result_from_usage")(
                    int((time.monotonic() - started) * 1000),
                    usage_sink,
                ),
            )
        raise
    except Exception as exc:
        if ctx is not None:
            ctx.completed_charges = tuple(usage_sink.get("_model_charges", {}).values())
            await langgraph_attr("hooks").run_failure(ctx, exc)
        raise

    if stream_errors:
        if ctx is not None:
            ctx.completed_charges = tuple(usage_sink.get("_model_charges", {}).values())
            await langgraph_attr("hooks").run_failure(ctx, stream_errors[0].error)
        return
    if ctx is not None:
        await langgraph_attr("hooks").run_post(
            ctx,
            langgraph_attr("_hook_result_from_usage")(
                int((time.monotonic() - started) * 1000), usage_sink
            ),
        )


def _append_run_message_id(msg_id_sink: list[str] | None, run_id: str | None) -> None:
    if msg_id_sink is None or not run_id or run_id in msg_id_sink:
        return
    msg_id_sink.append(run_id)
