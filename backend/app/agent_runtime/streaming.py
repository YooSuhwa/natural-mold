from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator, Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol, cast

import meteorjson
from langgraph.errors import GraphInterrupt
from langgraph.types import Command

from app.agent_runtime import event_names
from app.agent_runtime.builder_v3.interrupts import BUILDER_REVIEW, builder_review_payload
from app.agent_runtime.event_broker import BrokeredEvent, EventBroker
from app.agent_runtime.journal_continuity import (
    JOURNAL_GAP_BEFORE,
    journal_commit_interval,
    trim_journal_retry_buffer,
)
from app.agent_runtime.langgraph_compaction_start import is_internal_summary
from app.agent_runtime.memory_event_projection import (
    MEMORY_TOOL_NAMES,
    memory_event_from_tool_result,
)
from app.agent_runtime.message_utils import content_to_text, extract_usage_breakdown
from app.agent_runtime.protocol_egress import project_and_redact_protocol_data
from app.agent_runtime.run_start_events import excluded_capabilities_payload
from app.agent_runtime.stream_error_messages import public_stream_error_message
from app.agent_runtime.usage_timing import compute_usage_timing
from app.marketplace.redaction import redact_keys

logger = logging.getLogger(__name__)


_FLUSH_BATCH_SIZE = 32
_FLUSH_INTERVAL_SECONDS = 2.0
_MAX_INFLIGHT_FLUSHES = 4
_MAX_RETRY_BUFFER_EVENTS = 5000


PersistCallback = Callable[[list[dict[str, Any]]], Awaitable[None]]


class ArtifactEventRecorder(Protocol):
    async def prepare(self) -> None: ...

    async def collect_after_tool_result(
        self,
        *,
        tool_name: str,
        tool_call_id: str | None,
    ) -> list[dict[str, Any]]: ...


@dataclass(frozen=True)
class StreamErrorRecord:
    """Typed sink record for stream-visible runtime failures."""

    error: Exception
    message: str


def format_sse(event: str, data: dict[str, Any], *, event_id: str | None = None) -> str:
    payload = meteorjson.dumps(data).decode()
    if event_id:
        return f"event: {event}\nid: {event_id}\ndata: {payload}\n\n"
    return f"event: {event}\ndata: {payload}\n\n"


def _message_to_trace_input(message: Any) -> dict[str, Any] | Any:
    if isinstance(message, dict):
        return {key: _trace_input_payload(value) for key, value in message.items()}

    msg_type = getattr(message, "type", None)
    content = getattr(message, "content", None)
    if isinstance(msg_type, str) and content is not None:
        payload: dict[str, Any] = {
            "role": "user" if msg_type == "human" else msg_type,
            "content": content_to_text(content),
        }
        name = getattr(message, "name", None)
        if isinstance(name, str) and name:
            payload["name"] = name
        msg_id = getattr(message, "id", None)
        if isinstance(msg_id, str) and msg_id:
            payload["id"] = msg_id
        return payload

    return _trace_input_payload(message)


def _trace_input_payload(value: Any) -> Any:
    if value is None or isinstance(value, str | int | float | bool):
        return value
    if isinstance(value, Command):
        return {"resume": _trace_input_payload(value.resume)}
    if isinstance(value, dict):
        return {key: _trace_input_payload(item) for key, item in value.items()}
    if isinstance(value, list | tuple):
        return [_message_to_trace_input(item) for item in value]
    return str(value)


def _debug_input_for_message_start(actual_input: Any) -> Any:
    if actual_input is None:
        return None
    return redact_keys(_trace_input_payload(actual_input))


_INTERNAL_TOOL_NAMES: frozenset[str] = frozenset({"ToolSelectionResponse"})
_REDACTED_MEMORY_FIELD = "<redacted>"


def sanitize_tool_call_parameters(tool_name: str, args: Any) -> Any:
    parameters = redact_keys(args)
    if tool_name not in MEMORY_TOOL_NAMES or not isinstance(parameters, dict):
        return parameters
    safe = dict(parameters)
    if "content" in safe:
        safe["content"] = _REDACTED_MEMORY_FIELD
    if safe.get("reason") is not None:
        safe["reason"] = _REDACTED_MEMORY_FIELD
    return safe


def enrich_subagent_tool_call_parameters(
    tool_name: str,
    parameters: Any,
    subagent_display_names: dict[str, str] | None,
) -> Any:
    if tool_name != "task" or not isinstance(parameters, dict):
        return parameters
    runtime_name = parameters.get("subagent_type")
    if not isinstance(runtime_name, str) or not subagent_display_names:
        return parameters
    display_name = subagent_display_names.get(runtime_name)
    if not display_name:
        return parameters
    return {
        **parameters,
        "agent_runtime_name": runtime_name,
        "agent_name": display_name,
    }


def _is_tool_selector_json(text: str) -> bool:
    """Check if text is LLMToolSelectorMiddleware output like {"tools":[...]}.

    ADR-004: PatchToolCallsMiddleware는 before_agent() 훅만 구현.
    스트림 이벤트를 필터링하지 않으므로 이 필터가 여전히 필요.

    Strict: only matches when "tools" is the sole key to avoid
    false positives on legitimate agent JSON output.
    """
    try:
        parsed = json.loads(text)
        return (
            isinstance(parsed, dict)
            and set(parsed.keys()) == {"tools"}
            and isinstance(parsed["tools"], list)
        )
    except (json.JSONDecodeError, ValueError):
        return False


def _interrupt_to_standard_chunk(
    intr_id: str, intr_value: dict[str, Any] | None
) -> dict[str, Any] | None:
    """LangGraph interrupt value를 표준 wire chunk로 정규화.

    - 표준 미들웨어 ``HITLRequest`` (action_requests/review_configs): 그대로 사용.
    - 자체 ``ask_user.py`` native interrupt (``{"type":"ask_user","question",
      "options"}``): 표준 ``respond`` 단일 액션으로 어댑트. 표준 미들웨어가
      ask_user 도구를 wrap하면 자연스럽게 도달 X — fallback 안전망.
    - 그 외 dict: skip (None 반환).
    """
    if intr_value is None:
        return None
    if intr_value.get(BUILDER_REVIEW) is True:
        review = builder_review_payload(intr_value)
        if review is not None:
            return {"interrupt_id": intr_id, **review}
    if "action_requests" in intr_value and "review_configs" in intr_value:
        return {
            "interrupt_id": intr_id,
            "action_requests": intr_value["action_requests"],
            "review_configs": intr_value["review_configs"],
        }
    if intr_value.get("type") == "ask_user":
        args = {key: value for key, value in intr_value.items() if key != "type"}
        if "mode" not in args:
            args = {
                "question": args.get("question") or "",
                "options": args.get("options") or [],
            }
        return {
            "interrupt_id": intr_id,
            "action_requests": [
                {
                    "id": intr_id or "ask_user",
                    "name": "ask_user",
                    "args": args,
                    "type": "tool_call",
                }
            ],
            "review_configs": [
                {
                    "action_name": "ask_user",
                    "allowed_decisions": ["respond"],
                }
            ],
        }
    if intr_value.get("type") == "room_peer_wait":
        from app.approvals.room_native_peer import peer_wait_receipt

        if peer_wait_receipt(intr_value) is not None:
            return {"interrupt_id": intr_id, "type": "room_peer_wait"}
        return None
    if intr_value.get("type") in {"auth_required", "workflow_wait"}:
        return {"interrupt_id": intr_id, **intr_value}
    return None


async def stream_agent_response(
    agent: Any,
    input_: list[Any] | Command | dict[str, Any] | None,
    config: dict[str, Any],
    *,
    cost_per_input_token: float | None = None,
    cost_per_output_token: float | None = None,
    usage_sink: dict[str, Any] | None = None,
    trace_sink: list[dict[str, Any]] | None = None,
    msg_id_sink: list[str] | None = None,
    error_sink: list[StreamErrorRecord] | None = None,
    broker: EventBroker | None = None,
    persist_callback: PersistCallback | None = None,
    run_id: str | None = None,
    subagent_display_names: dict[str, str] | None = None,
    artifact_recorder: ArtifactEventRecorder | None = None,
    excluded_capabilities: list[dict[str, str]] | None = None,
) -> AsyncGenerator[str, None]:
    """Stream agent SSE events.

    ``usage_sink`` (optional) is populated in-place when the stream finishes
    so callers (executor, hook framework) can record the captured token /
    cost numbers without re-parsing SSE. Keys: ``prompt_tokens``,
    ``completion_tokens``, ``estimated_cost``.

    ``trace_sink`` (optional, W5) is appended to with the dict form of each
    SSE event ``{"id", "event", "data"}`` so callers can persist the full
    trace at end-of-turn without re-parsing SSE strings.

    ``broker`` (optional, W3-out M2): 라이브 stream의 dual-write 채널. 모든
    emit이 ``broker.publish_nowait`` 로 전파되어 끊긴 클라이언트가 GET resume
    으로 attach하면 즉시 라이브 토큰을 이어 받는다. finally에서 ``close()``.

    ``persist_callback`` (optional, W3-out M2): partial flush 콜백. 32 events
    또는 2초 도래 시 ``asyncio.create_task`` 로 fire-and-forget 호출 (emit의
    latency 0). caller(router)는 fresh DB session으로 ``append_events`` 를
    호출하는 콜백을 바인딩한다.

    ``run_id`` (optional, W3-out M2): assistant_msg_id로 사용할 외부 주입 UUID
    문자열. router가 broker key + X-Run-Id 헤더와 일관되게 맞추기 위해 미리
    생성. None이면 기존처럼 자체 생성 (legacy / 단위 테스트 호환).
    """
    msg_id = run_id or str(uuid.uuid4())

    seq = 0
    flush_buffer: list[dict[str, Any]] = []
    journal_interval = journal_commit_interval(msg_id)
    last_flush_at = time.monotonic() - (journal_interval or 0.0)
    flush_timer: asyncio.TimerHandle | None = None
    closing = False
    background_persist_tasks: set[asyncio.Task[None]] = set()
    persist_lock = asyncio.Lock()
    retry_buffer: list[dict[str, Any]] = []

    async def _safe_persist(chunk: list[dict[str, Any]]) -> None:
        """Append the previous failed prefix and this flush in producer order."""
        nonlocal retry_buffer
        if persist_callback is None:
            return
        async with persist_lock:
            pending = retry_buffer + chunk if retry_buffer else chunk
            try:
                await persist_callback(pending)
            except Exception:
                logger.exception(
                    "partial flush persist_callback failed (run_id=%s) — queued for retry",
                    msg_id,
                )
                retry_buffer = pending.copy()
                overflow = trim_journal_retry_buffer(retry_buffer, _MAX_RETRY_BUFFER_EVENTS)
                if overflow:
                    logger.warning(
                        "retry_buffer overflow (run_id=%s) — dropped %d oldest "
                        "events to stay under cap=%d",
                        msg_id,
                        overflow,
                        _MAX_RETRY_BUFFER_EVENTS,
                    )
            else:
                retry_buffer.clear()

    def flush_partial() -> None:
        nonlocal flush_timer, last_flush_at
        if flush_timer is not None:
            flush_timer.cancel()
            flush_timer = None
        if not flush_buffer and not retry_buffer:
            return
        chunk = flush_buffer.copy()
        flush_buffer.clear()
        last_flush_at = time.monotonic()
        task = asyncio.create_task(_safe_persist(chunk))
        background_persist_tasks.add(task)
        task.add_done_callback(persist_done)

    def schedule_partial() -> None:
        nonlocal flush_timer
        if len(background_persist_tasks) >= _MAX_INFLIGHT_FLUSHES:
            return
        if not flush_buffer and (not retry_buffer or background_persist_tasks):
            return
        remaining = last_flush_at + (journal_interval or _FLUSH_INTERVAL_SECONDS) - time.monotonic()
        if len(flush_buffer) >= _FLUSH_BATCH_SIZE or remaining <= 0:
            flush_partial()
        elif journal_interval is not None and flush_timer is None:
            flush_timer = asyncio.get_running_loop().call_later(remaining, flush_partial)

    def persist_done(task: asyncio.Task[None]) -> None:
        background_persist_tasks.discard(task)
        if journal_interval is not None and not closing:
            schedule_partial()

    def emit(event: str, data: dict[str, Any]) -> str:
        nonlocal seq
        seq += 1
        event_id = f"{msg_id}-{seq}"
        live_data = project_and_redact_protocol_data(event, data, redact_memory=False)
        shared_data = project_and_redact_protocol_data(event, live_data)
        evt_dict: dict[str, Any] = {"id": event_id, "event": event, "data": shared_data}
        if trace_sink is not None:
            trace_sink.append(evt_dict)
        if broker is not None:
            broker.publish_nowait(cast(BrokeredEvent, evt_dict))
        if persist_callback is not None:
            flush_buffer.append(evt_dict)
            schedule_partial()
        return format_sse(event, live_data, event_id=event_id)

    actual_input: Any
    if input_ is None:
        actual_input = None
    elif isinstance(input_, (Command, dict)):
        actual_input = input_
    else:
        actual_input = {"messages": input_}

    full_content = ""
    was_interrupted = False
    stream_failed = False
    usage_data: dict[str, int | float] = {}
    first_token_at: float | None = None
    emitted_tool_call_keys: set[tuple[str, str]] = set()
    _buf = ""
    _brace_depth = 0

    _seen_ai_msg_ids: set[str] = set()

    if artifact_recorder is not None:
        try:
            await artifact_recorder.prepare()
        except Exception:
            logger.exception("artifact recorder prepare failed (run_id=%s)", msg_id)
            artifact_recorder = None

    start_data: dict[str, Any] = {"id": msg_id, "role": "assistant"}
    debug_input = _debug_input_for_message_start(actual_input)
    if debug_input is not None:
        start_data["input"] = debug_input
    stream_started_at = time.monotonic()
    try:
        yield emit(event_names.MESSAGE_START, start_data)
        if excluded := excluded_capabilities_payload(excluded_capabilities):
            yield emit(event_names.EXCLUDED_CAPABILITIES, excluded)
        try:
            async for chunk in agent.astream(
                actual_input,
                config=config,
                stream_mode="messages",
            ):
                msg, metadata = chunk
                chunk_tags = (metadata or {}).get("tags") or []
                if "builder:internal" in chunk_tags:
                    continue
                if is_internal_summary(metadata):
                    continue
                extracted = extract_usage_breakdown(
                    msg,
                    cost_per_input_token=cost_per_input_token,
                    cost_per_output_token=cost_per_output_token,
                )
                if extracted is not None:
                    usage_data = {
                        "prompt_tokens": extracted.prompt_tokens,
                        "completion_tokens": extracted.completion_tokens,
                        "cache_creation_tokens": extracted.cache_creation_tokens,
                        "cache_read_tokens": extracted.cache_read_tokens,
                    }
                    if extracted.estimated_cost is not None:
                        usage_data["estimated_cost"] = extracted.estimated_cost
                    if usage_sink is not None:
                        if extracted.estimated_cost is None:
                            usage_sink.pop("estimated_cost", None)
                        usage_sink.update(usage_data)
                if msg_id_sink is not None and msg.type in ("ai", "AIMessageChunk"):
                    raw_id = getattr(msg, "id", None)
                    if isinstance(raw_id, str) and raw_id and raw_id not in _seen_ai_msg_ids:
                        _seen_ai_msg_ids.add(raw_id)
                        msg_id_sink.append(raw_id)
                if hasattr(msg, "content") and msg.content and msg.type in ("ai", "AIMessageChunk"):
                    delta = content_to_text(msg.content)
                    if delta:
                        if first_token_at is None:
                            first_token_at = time.monotonic()
                        _pending = ""
                        for ch in delta:
                            if ch == "{" and _brace_depth == 0:
                                if _pending:
                                    full_content += _pending
                                    yield emit(event_names.CONTENT_DELTA, {"delta": _pending})
                                    _pending = ""
                                _brace_depth = 1
                                _buf = ch
                            elif _brace_depth > 0:
                                _buf += ch
                                if ch == "{":
                                    _brace_depth += 1
                                elif ch == "}":
                                    _brace_depth -= 1
                                    if _brace_depth == 0:
                                        if _is_tool_selector_json(_buf):
                                            _buf = ""
                                        else:
                                            full_content += _buf
                                            yield emit(event_names.CONTENT_DELTA, {"delta": _buf})
                                            _buf = ""
                            else:
                                _pending += ch
                        if _pending:
                            full_content += _pending
                            yield emit(event_names.CONTENT_DELTA, {"delta": _pending})

                if hasattr(msg, "tool_calls") and msg.tool_calls:
                    for tc in msg.tool_calls:
                        tc_name = tc.get("name", "")
                        if not tc_name or tc_name in _INTERNAL_TOOL_NAMES:
                            continue
                        tc_id = tc.get("id") or ""
                        if tc_id:
                            key = (tc_name, tc_id)
                            if key in emitted_tool_call_keys:
                                continue
                            emitted_tool_call_keys.add(key)
                        parameters = sanitize_tool_call_parameters(
                            tc_name,
                            tc.get("args", {}),
                        )
                        parameters = enrich_subagent_tool_call_parameters(
                            tc_name,
                            parameters,
                            subagent_display_names,
                        )
                        start_payload = {
                            "tool_name": tc_name,
                            "parameters": parameters,
                        }
                        if tc_id:
                            start_payload["tool_call_id"] = tc_id
                        yield emit(event_names.TOOL_CALL_START, start_payload)

                if msg.type == "tool":
                    tool_name = msg.name if hasattr(msg, "name") else ""
                    if tool_name not in _INTERNAL_TOOL_NAMES:
                        result = msg.content if isinstance(msg.content, str) else str(msg.content)
                        result_payload = {"tool_name": tool_name, "result": result}
                        tool_call_id = getattr(msg, "tool_call_id", None)
                        if isinstance(tool_call_id, str) and tool_call_id:
                            result_payload["tool_call_id"] = tool_call_id
                        yield emit(event_names.TOOL_CALL_RESULT, result_payload)
                        if artifact_recorder is not None:
                            try:
                                normalized_tool_call_id = (
                                    tool_call_id if isinstance(tool_call_id, str) else None
                                )
                                artifact_events = await artifact_recorder.collect_after_tool_result(
                                    tool_name=tool_name,
                                    tool_call_id=normalized_tool_call_id,
                                )
                            except Exception:
                                logger.exception(
                                    "artifact recorder collect failed (run_id=%s, tool=%s)",
                                    msg_id,
                                    tool_name,
                                )
                                artifact_events = []
                            for payload in artifact_events:
                                yield emit(event_names.FILE_EVENT, payload)
                        memory_event = memory_event_from_tool_result(
                            tool_name,
                            result,
                        )
                        if memory_event is not None:
                            event, payload = memory_event
                            yield emit(event, payload)

        except GraphInterrupt:
            was_interrupted = True
        except Exception as e:
            stream_failed = True
            error_record = StreamErrorRecord(error=e, message=public_stream_error_message(e))
            if error_sink is not None:
                error_sink.append(error_record)
            yield emit(event_names.ERROR, {"message": error_record.message})

        if _buf:
            full_content += _buf

        try:
            state = await agent.aget_state(config)
            if state.tasks:
                for task in state.tasks:
                    if task.interrupts:
                        for intr in task.interrupts:
                            intr_id = str(getattr(intr, "id", None) or getattr(intr, "ns", ""))
                            intr_value = intr.value if isinstance(intr.value, dict) else None
                            chunk = _interrupt_to_standard_chunk(intr_id, intr_value)
                            if chunk is not None:
                                yield emit(event_names.INTERRUPT, chunk)
        except Exception:
            logger.warning("aget_state failed (interrupt check)", exc_info=True)
            if was_interrupted:
                yield emit(
                    event_names.INTERRUPT,
                    {
                        "interrupt_id": "",
                        "action_requests": [],
                        "review_configs": [],
                    },
                )

        if usage_sink is not None and usage_data:
            usage_sink.update(usage_data)

        if usage_data:
            usage_data.update(
                compute_usage_timing(
                    started_at=stream_started_at,
                    first_token_at=first_token_at,
                    completion_tokens=int(usage_data.get("completion_tokens", 0) or 0),
                )
            )

        yield emit(
            event_names.MESSAGE_END,
            {
                "usage": usage_data,
                "content": full_content,
                "status": "failed" if stream_failed else "completed",
            },
        )
    finally:
        closing = True
        if flush_timer is not None:
            flush_timer.cancel()
        if background_persist_tasks:
            await asyncio.gather(*background_persist_tasks, return_exceptions=True)
        if persist_callback is not None and (retry_buffer or flush_buffer):
            final_chunks: list[list[dict[str, Any]]] = []
            if retry_buffer:
                final_chunks.append(retry_buffer.copy())
                retry_buffer.clear()
            if flush_buffer:
                final_chunks.append(flush_buffer.copy())
                flush_buffer.clear()
            lost_prefix = False
            for chunk in final_chunks:
                if lost_prefix:
                    chunk[0] = {**chunk[0], JOURNAL_GAP_BEFORE: True}
                try:
                    await persist_callback(chunk)
                except Exception:
                    lost_prefix = True
                    logger.exception(
                        "final flush persist_callback failed "
                        "(run_id=%s) — %d events permanently lost",
                        msg_id,
                        len(chunk),
                    )
        if broker is not None:
            broker.close()
