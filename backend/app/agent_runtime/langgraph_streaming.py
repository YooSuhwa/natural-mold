from __future__ import annotations

import time
import uuid
from collections.abc import AsyncGenerator, AsyncIterator
from functools import partial
from typing import Any

from langgraph.types import Command

from app.agent_runtime import langgraph_event_projection as projection
from app.agent_runtime import langgraph_stream_ingestion
from app.agent_runtime.chat_steer_protocol import SteerReceiptFeed, uses_steer_channel
from app.agent_runtime.event_broker import EventBroker
from app.agent_runtime.journal_continuity import journal_commit_interval
from app.agent_runtime.langgraph_compaction_start import SummaryStart, with_compaction_starts
from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.langgraph_lifecycle_events import (
    error_protocol_event,
    lifecycle_protocol_event,
    terminal_lifecycle_event,
)
from app.agent_runtime.langgraph_message_identity import collect_root_ai_message_id
from app.agent_runtime.langgraph_pending_inputs import pending_input_requested_events
from app.agent_runtime.langgraph_tool_event_synthesis import synthesize_tool_events_from_values
from app.agent_runtime.offload_protocol_projection import project_offload_egress_data
from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.agent_runtime.protocol_side_effects import (
    ToolResultIndex,
    prepare_artifact_recorder,
)
from app.agent_runtime.protocol_usage import DeferredFinishUsage, collect_protocol_usage_event
from app.agent_runtime.recovery_stream import (
    UsageKey,
    current_turn_messages,
    recovery_stream_cursor,
    tool_event_key,
)
from app.agent_runtime.run_error_codes import protected_stream_error
from app.agent_runtime.run_metrics import RunMetricsAccumulator, event_has_model_content
from app.agent_runtime.run_start_events import head_event_specs
from app.agent_runtime.stream_error_messages import public_stream_error_message
from app.agent_runtime.streaming import (
    ArtifactEventRecorder,
    PersistCallback,
    StreamErrorRecord,
)
from app.chat_recovery.fence import current_run_fence
from app.config import settings
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_control_protocol import bound_room_controls
from app.models.conversation_run import RUN_TERMINAL_STATUSES

_compaction_history_id = projection.compaction_history_id
_annotate_session_consent_eligibility = projection.annotate_session_consent_eligibility


def _project_offload_egress_data(data: Any) -> Any:
    return project_offload_egress_data(data)


async def stream_agent_response_langgraph(
    agent: Any,
    input_: list[Any] | Command | dict[str, Any] | None,
    config: dict[str, Any],
    *,
    trace_sink: list[dict[str, Any]] | None = None,
    cost_per_input_token: float | None = None,
    cost_per_output_token: float | None = None,
    usage_sink: dict[str, Any] | None = None,
    msg_id_sink: list[str] | None = None,
    error_sink: list[StreamErrorRecord] | None = None,
    broker: EventBroker | None = None,
    persist_callback: PersistCallback | None = None,
    run_id: str | None = None,
    artifact_recorder: ArtifactEventRecorder | None = None,
    subagent_display_names: dict[str, str] | None = None,
    recalled_memories: list[dict[str, Any]] | None = None,
    skill_draft_brief: dict[str, Any] | None = None,
    excluded_capabilities: list[dict[str, str]] | None = None,
    session_consent_tools: list[str] | None = None,
    run_metrics: RunMetricsAccumulator | None = None,
    steer_receipts: SteerReceiptFeed | None = None,
    output_policy: GatePolicy | None = None,
    room_controls_enabled: bool = False,
) -> AsyncGenerator[str, None]:
    if output_policy is not None and not output_policy.project_output:
        output_policy = None
    msg_id = run_id or str(uuid.uuid4())
    thread_id = langgraph_stream_ingestion.thread_id_from_config(config, msg_id)
    continuation = recovery_stream_cursor(msg_id, thread_id)
    delivery = ProtocolEventDelivery(
        continuation=continuation,
        journal_interval=journal_commit_interval(msg_id),
        run_id=msg_id,
        thread_id=thread_id,
        output_policy=output_policy,
        room_tools=bound_room_controls(agent, output_policy, room_controls_enabled),
        msg_id_sink=msg_id_sink,
        trace_sink=trace_sink,
        broker=broker,
        persist_callback=persist_callback,
        session_consent_tools=session_consent_tools,
    )
    side_effect_seq = 0
    deferred_empty_input_requested: StoredProtocolEvent | None = None
    seen_usage_keys = set(continuation.usage_keys) if continuation else set()
    child_usage_keys: dict[tuple[str, ...], set[UsageKey]] = {}
    deferred_usage = DeferredFinishUsage()
    side_effect_calls = ToolResultIndex()
    seen_synthesized_tool_call_ids: set[str] = set()
    dedupe_tool_events = continuation is not None or current_run_fence() is not None
    durable_phases: set[tuple[tuple[str, ...], str, str]] = set()
    if continuation:
        durable_phases.update(continuation.child_tool_phases)
        durable_phases.update(((), phase, call_id) for phase, call_id in continuation.tool_phases)
    replaying_values = continuation is not None
    compaction_namespace: tuple[str, ...] | None = None
    compaction_done_emitted = False
    previous_cutoffs: dict[tuple[str, ...], tuple[int, str | None] | None] = {}
    stream_started_at = time.monotonic()
    first_token_at: float | None = None
    if output_policy is not None and run_metrics is not None:
        run_metrics.protect_producer_metrics()
    protected_files = output_policy is not None and output_policy.surface == "web_chat"
    if output_policy is None or protected_files:
        artifact_recorder = await prepare_artifact_recorder(artifact_recorder, run_id=msg_id)

    def usage_keys(scope: tuple[str, ...]) -> set[UsageKey]:
        if output_policy is not None and scope:
            return child_usage_keys.setdefault(scope, set())
        return seen_usage_keys

    async def flush_finish_usage(scopes: tuple[tuple[str, ...], ...]) -> AsyncIterator[str]:
        for scope in scopes:
            if remaining := deferred_usage.drain(scope, usage_keys(scope)):
                async for chunk in delivery.emit_chunks(remaining):
                    yield chunk

    def observe_usage(
        event: StoredProtocolEvent, *, finish: bool = False
    ) -> StoredProtocolEvent | None:
        nonlocal first_token_at, side_effect_seq
        if (
            event["method"] == "values"
            and isinstance(data := event["data"], dict)
            and isinstance(messages := data.get("messages"), list)
        ):
            current = current_turn_messages(messages)
            if run_metrics is not None:
                scope = tuple(event["namespace"])
                current = [
                    msg
                    for msg in current
                    if not isinstance(msg, dict)
                    or not run_metrics.is_baseline_message(
                        scope, msg.get("id") or msg.get("assistant_msg_id")
                    )
                ]
            event = {**event, "data": {**data, "messages": current}}
        if first_token_at is None and event_has_model_content(
            event, bounded_usage=output_policy is not None
        ):
            first_token_at = time.monotonic()
        usage, side_effect_seq = collect_protocol_usage_event(
            event,
            next_seq=side_effect_seq,
            seen_keys=set() if finish else usage_keys(tuple(event["namespace"])),
            usage_sink=None if continuation and event["method"] == "values" else usage_sink,
            cost_per_input_token=cost_per_input_token,
            cost_per_output_token=cost_per_output_token,
            started_at=stream_started_at,
            first_token_at=first_token_at,
            bounded_usage=output_policy is not None,
        )
        return usage

    def tool_phase_already_sent(event: StoredProtocolEvent) -> bool:
        key = tool_event_key(event, include_errors=True)
        if not dedupe_tool_events or key is None:
            return False
        phase = (tuple(event["namespace"]), *key)
        if phase in durable_phases:
            return True
        durable_phases.add(phase)
        return False

    def emit(event: StoredProtocolEvent) -> AsyncIterator[str]:
        if run_metrics is not None:
            run_metrics.observe(event)
        return delivery.emit_chunks(event)

    async def emit_effects(
        event: StoredProtocolEvent, *, repeated: bool = False
    ) -> AsyncIterator[str]:
        nonlocal side_effect_seq
        if output_policy is not None:
            if protected_files and artifact_recorder is not None and not repeated:
                for payload in await side_effect_calls.registered_files(event, artifact_recorder):
                    yield await delivery.emit_registered_file(payload)
            return
        effects, side_effect_seq = await side_effect_calls.collect(
            event,
            artifact_recorder=artifact_recorder,
            next_seq=side_effect_seq,
            repeated_phase=repeated,
        )
        for effect in effects:
            async for chunk in emit(effect):
                yield chunk

    def emit_head_event(name: str, payload: dict[str, Any], suffix: str) -> AsyncIterator[str]:
        nonlocal side_effect_seq
        side_effect_seq += 1
        return emit(
            projection.head_custom_event(
                run_id=msg_id,
                thread_id=thread_id,
                seq=side_effect_seq,
                name=name,
                payload=payload,
                stable_suffix=suffix,
            )
        )

    events = with_compaction_starts(
        partial(
            langgraph_stream_ingestion.iter_ingested_protocol_events,
            agent,
            langgraph_stream_ingestion.actual_input(input_),
            run_id=msg_id,
            thread_id=thread_id,
        ),
        config,
        enabled=settings.compaction_marker_enabled,
    )
    try:
        started_event = lifecycle_protocol_event(
            run_id=msg_id, thread_id=thread_id, seq=0, event="running"
        )
        if continuation is None or started_event["id"] not in continuation.event_ids:
            async for chunk in emit(started_event):
                yield chunk
        for name, payload, suffix in head_event_specs(
            subagent_display_names=subagent_display_names,
            recalled_memories=recalled_memories,
            skill_draft_brief=skill_draft_brief,
            excluded_capabilities=excluded_capabilities,
        ):
            if continuation is None or f"{msg_id}:{suffix}" not in continuation.event_ids:
                async for chunk in emit_head_event(name, payload, suffix):
                    yield chunk

        async for ingested in delivery.read_events(events):
            if isinstance(ingested, SummaryStart) or projection.is_summary_token_event(
                ingested.event
            ):
                if settings.compaction_marker_enabled and compaction_namespace is None:
                    compaction_namespace = (
                        ingested.namespace
                        if isinstance(ingested, SummaryStart)
                        else tuple(ingested.event["namespace"])
                    )
                    side_effect_seq += 1
                    async for chunk in emit(
                        projection.compaction_event(
                            run_id=msg_id, thread_id=thread_id, seq=side_effect_seq, state="running"
                        )
                    ):
                        yield chunk
                continue

            event = ingested.event
            method, data = event["method"], event["data"]
            if continuation is not None and (
                continuation.already_published_steer_message(event)
                or continuation.already_started_child(event)
            ):
                continue
            if uses_steer_channel(event):
                continue
            terminal = (
                method == "lifecycle"
                and isinstance(data, dict)
                and data.get("event") in RUN_TERMINAL_STATUSES
            )
            if output_policy is not None and terminal:
                scopes = (
                    (tuple(event["namespace"]),) if event["namespace"] else deferred_usage.scopes()
                )
                async for chunk in flush_finish_usage(scopes):
                    yield chunk
            if steer_receipts is not None and not event["namespace"]:
                if terminal or method in {"values", "updates"}:
                    for receipt in await steer_receipts.changed_events(
                        first_seq=delivery.max_emitted_seq + 1, force=terminal
                    ):
                        if continuation is None or receipt["id"] not in continuation.event_ids:
                            async for chunk in emit(receipt):
                                yield chunk
                if terminal:
                    steer_receipts = None
            if tool_phase_already_sent(event):
                if output_policy is None:
                    async for chunk in emit_effects(event, repeated=True):
                        yield chunk
                continue
            repeated_values = False
            if continuation and replaying_values and method == "values" and not event["namespace"]:
                replaying_values = False
                repeated_values = await delivery.is_replayed_state(event, continuation.last_values)
            is_empty_v3_interrupt = (
                ingested.source == "v3" and projection.is_empty_input_requested_event(event)
            )
            if is_empty_v3_interrupt:
                deferred_empty_input_requested = event
                continue

            if settings.compaction_marker_enabled and event["method"] == "values":
                namespace = tuple(event["namespace"])
                cutoff = projection.compaction_cutoff(event)
                fresh_commit = (
                    namespace in previous_cutoffs and previous_cutoffs[namespace] != cutoff
                )
                previous_cutoffs[namespace] = cutoff
                if (
                    cutoff is not None
                    and fresh_commit
                    and namespace == compaction_namespace
                    and not compaction_done_emitted
                ):
                    compaction_done_emitted = True
                    side_effect_seq += 1
                    async for chunk in emit(
                        projection.compaction_event(
                            run_id=msg_id,
                            thread_id=thread_id,
                            seq=side_effect_seq,
                            state="done",
                            history_id=_compaction_history_id(event),
                            cutoff_index=cutoff[0],
                        )
                    ):
                        yield chunk

            if output_policy is None:
                collect_root_ai_message_id(event, msg_id_sink)
            defer_finish = output_policy is not None and deferred_usage.is_finish(event)
            usage_event = (
                observe_usage(event, finish=defer_finish) if output_policy is not None else None
            )
            checked_count = len(delivery.emitted)
            if usage_event is not None and run_metrics is not None and not repeated_values:
                run_metrics.observe(usage_event)
            if not repeated_values:
                async for chunk in emit(event):
                    yield chunk
            if defer_finish and usage_event is not None:
                scope = tuple(event["namespace"])
                earlier = deferred_usage.drain(scope, usage_keys(scope))
                if len(delivery.emitted) > checked_count:
                    bound = deferred_usage.hold(usage_event, delivery.emitted[-1])
                    if bound and run_metrics is not None:
                        run_metrics.observe(bound)
                if earlier:
                    async for chunk in delivery.emit_chunks(earlier):
                        yield chunk
                usage_event = None
            if output_policy is None or output_policy.surface == "web_chat":
                for chunk in await delivery.emit_canonical_interrupts(event):
                    yield chunk
            if output_policy is None:
                usage_event = observe_usage(event)
            if usage_event is not None and not repeated_values:
                if output_policy is not None and method == "values":
                    deferred_usage.prefer_values(usage_event)
                if output_policy is None and run_metrics is not None:
                    run_metrics.observe(usage_event)
                async for chunk in delivery.emit_chunks(usage_event):
                    yield chunk
            if output_policy is not None and (
                not protected_files
                or artifact_recorder is None
                or event["namespace"]
                or repeated_values
            ):
                continue
            async for chunk in emit_effects(event):
                yield chunk

            if ingested.source == "v3":
                tool_source: StoredProtocolEvent = event
                if (
                    (continuation or protected_files)
                    and event["method"] == "values"
                    and isinstance(event["data"], dict)
                ):
                    messages = event["data"].get("messages")
                    if isinstance(messages, list):
                        tool_source = {
                            **event,
                            "data": {"messages": current_turn_messages(messages)},
                        }
                for tool_event in synthesize_tool_events_from_values(
                    tool_source,
                    seen_tool_call_ids=seen_synthesized_tool_call_ids,
                    baseline_completed_tool_call_source_identities=(
                        run_metrics.baseline_completed_tool_call_source_identities
                        if run_metrics is not None and continuation is None
                        else ()
                    ),
                    first_seq=delivery.max_emitted_seq + 1,
                ):
                    repeated = tool_phase_already_sent(tool_event)
                    if not repeated and output_policy is None:
                        async for chunk in emit(tool_event):
                            yield chunk
                    async for chunk in emit_effects(tool_event, repeated=repeated):
                        yield chunk

        async for chunk in flush_finish_usage(deferred_usage.scopes()):
            yield chunk
        if steer_receipts is not None:
            for receipt in await steer_receipts.changed_events(
                first_seq=delivery.max_emitted_seq + 1, force=True
            ):
                if continuation is None or receipt["id"] not in continuation.event_ids:
                    async for chunk in emit(receipt):
                        yield chunk
        pending_events = await pending_input_requested_events(
            agent,
            config,
            run_id=msg_id,
            thread_id=thread_id,
            emitted=delivery.emitted,
        )
        for pending_event in pending_events:
            async for chunk in emit(pending_event):
                yield chunk
        if not pending_events and deferred_empty_input_requested is not None:
            async for chunk in emit(deferred_empty_input_requested):
                yield chunk
        async for chunk in emit(
            lifecycle_protocol_event(
                run_id=msg_id,
                thread_id=thread_id,
                seq=delivery.max_emitted_seq + 1,
                event=terminal_lifecycle_event(
                    has_pending_input=delivery.input_requested_emitted or bool(pending_events)
                ),
            )
        ):
            yield chunk
    except Exception as exc:
        if output_policy is not None:
            exc = protected_stream_error(exc)
        record = StreamErrorRecord(error=exc, message=public_stream_error_message(exc))
        gate_reason = (
            exc.reason if output_policy is not None and isinstance(exc, GateRejected) else None
        )
        if error_sink is not None:
            error_sink.append(record)
        try:
            async for chunk in flush_finish_usage(deferred_usage.scopes()):
                yield chunk
        except GateRejected:
            pass
        async for chunk in emit(
            lifecycle_protocol_event(
                run_id=msg_id,
                thread_id=thread_id,
                seq=delivery.max_emitted_seq + 1,
                event="failed",
                error_message=record.message,
                gate_reason=gate_reason,
            )
        ):
            yield chunk
        async for chunk in emit(
            error_protocol_event(
                run_id=msg_id,
                thread_id=thread_id,
                seq=delivery.max_emitted_seq + 1,
                exc=exc,
                gate_reason=gate_reason,
            )
        ):
            yield chunk
    finally:
        try:
            await events.aclose()
        finally:
            await delivery.close()
