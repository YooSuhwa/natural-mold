from __future__ import annotations

import json
from collections.abc import AsyncIterator
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import pytest
from ag_ui.core import TextMessageContentEvent
from langchain_core.language_models._compat_bridge import message_to_events
from langchain_core.messages import AIMessage

from app.agent_runtime import langgraph_streaming, usage_timing
from app.agent_runtime.ag_ui_v1_entities import PublicChatEntities
from app.agent_runtime.moldy_budget import MainInputLimitExceeded, MainInputLimitMissing
from app.agent_runtime.protocol_events import stored_protocol_event
from app.agent_runtime.run_error_codes import run_error_code
from app.agent_runtime.run_metrics import RunMetricsAccumulator, event_has_model_content
from app.agent_runtime.streaming import StreamErrorRecord
from app.conversation_gate import ingress
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from tests.agent_runtime.langgraph_streaming_fixtures import ProtocolAgent, sse_payload
from tests.agent_runtime.test_run_metrics import FakeMonotonicClock

_RUN = "a8d127d1-3ea9-49d4-bd20-efbcb32d3972"
_THREAD = "167d3694-ae89-43ab-bdfd-be1235478963"
_POLICY = GatePolicy(tenant_id=UUID(_RUN), mode="enforce", prohibit_original=True)
_PHONE = "010-9123-8746"


def _values(seq: int, message: dict[str, Any], *namespace: str) -> dict[str, Any]:
    return {
        "type": "event",
        "method": "values",
        "params": {"data": {"messages": [message]}, "namespace": list(namespace)},
        "seq": seq,
    }


class TimedProducer(ProtocolAgent):
    def __init__(self, clock: FakeMonotonicClock, events: list[dict[str, Any]]) -> None:
        super().__init__(events)
        self.clock = clock

    async def astream_events(self, *_: Any, **__: Any) -> AsyncIterator[dict[str, Any]]:
        for event in self.events:
            self.clock.now = float(event["seq"])
            yield event


async def _stream(agent: Any, **kwargs: Any) -> list[dict[str, Any]]:
    return [
        sse_payload(chunk)
        async for chunk in langgraph_streaming.stream_agent_response_langgraph(
            agent, {"messages": []}, {"configurable": {"thread_id": _THREAD}}, run_id=_RUN, **kwargs
        )
        if chunk
    ]


def _reported(events: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        event["params"]["data"]["payload"]
        for event in events
        if event["method"] == "custom" and event["params"]["data"].get("name") == "usage"
    ]


@pytest.mark.parametrize(
    ("output", "reported", "expected"), [(1, None, None), (1, 0.75, 0.75), (0, None, 0.02)]
)
async def test_partial_model_rates_require_a_price_for_every_used_token(
    output: int, reported: float | None, expected: float | None
) -> None:
    prefix = {
        "type": "ai",
        "id": "answer",
        "usage_metadata": {"input_tokens": 2, "output_tokens": 0},
    }
    usage: dict[str, Any] = {"input_tokens": 2, "output_tokens": output}
    if reported is not None:
        usage["estimated_cost"] = reported
    final = {**prefix, "usage_metadata": usage}
    metrics = RunMetricsAccumulator(started_at=0.0)
    billing: dict[str, Any] = {}
    chunks = await _stream(
        ProtocolAgent([_values(1, prefix), _values(2, final)]),
        output_policy=_POLICY,
        run_metrics=metrics,
        usage_sink=billing,
        cost_per_input_token=0.01,
        cost_per_output_token=None,
    )
    last = _reported(chunks)[-1]
    assert last.get("estimated_cost") == billing.get("estimated_cost") == expected
    terminal = metrics.finalize("completed")
    assert (terminal.prompt_tokens, terminal.completion_tokens, terminal.estimated_cost) == (
        2,
        output,
        expected,
    )


@pytest.mark.parametrize("cost", [0.125, 0.0, None])
async def test_checked_text_preserves_reported_billing_and_producer_timing(
    cost: float | None, monkeypatch: pytest.MonkeyPatch
) -> None:
    clock = FakeMonotonicClock(0.0)
    for module in (langgraph_streaming, usage_timing):
        monkeypatch.setattr(module, "time", SimpleNamespace(monotonic=clock))

    detect = ingress.detect
    inspected_bodies = []

    def delayed_detector(text: str, packs: list[str]) -> Any:
        if _PHONE in text:
            clock.now += 0.25
            inspected_bodies.append(clock.now)
        return detect(text, packs)

    monkeypatch.setattr(ingress, "detect", delayed_detector)
    first = {"id": "answer", "type": "ai", "content": "연락처 " + _PHONE}
    usage: dict[str, Any] = {
        "input_tokens": 13,
        "output_tokens": 5,
        "total_tokens": 18,
        "input_token_details": {"cache_read": 3, "cache_creation": 2},
    }
    if cost is not None:
        usage["estimated_cost"] = cost
    events = [_values(1, first), _values(3, {**first, "usage_metadata": usage})]
    for policy in (None, _POLICY):
        clock.now = 0.0
        metrics = RunMetricsAccumulator(started_at=0.0, monotonic=clock)
        chunks = await _stream(
            TimedProducer(clock, events), output_policy=policy, run_metrics=metrics
        )
        [sample] = _reported(chunks)
        assert (sample["prompt_tokens"], sample["completion_tokens"]) == (13, 5)
        assert (sample["cache_read_tokens"], sample["cache_creation_tokens"]) == (3, 2)
        assert sample.get("estimated_cost") == cost
        assert (sample["ttft_ms"], sample["generation_ms"], sample["tokens_per_second"]) == (
            1000.0,
            3000.0,
            2.5,
        )
        terminal = metrics.finalize("completed")
        assert terminal.ttft_ms == 1000.0
        assert (terminal.prompt_tokens, terminal.completion_tokens, terminal.estimated_cost) == (
            13,
            5,
            cost,
        )
        if policy:
            assert inspected_bodies
            assert _PHONE not in json.dumps(chunks, ensure_ascii=False)


async def test_replayed_calls_and_same_child_message_id_have_independent_usage() -> None:
    usage = {"input_tokens": 9, "output_tokens": 2, "total_tokens": 11}
    msg = {"type": "ai", "id": "first", "content": "", "usage_metadata": usage}
    agent = ProtocolAgent(
        [
            _values(1, msg),
            _values(2, msg),
            _values(3, msg, "child"),
            _values(4, {**msg, "id": "last"}),
        ]
    )
    metrics = RunMetricsAccumulator(started_at=0.0)
    chunks = await _stream(agent, output_policy=_POLICY, run_metrics=metrics)
    samples = _reported(chunks)
    assert [item["assistant_msg_id"] for item in samples] == ["first", "first", "last"]
    assert all("ttft_ms" not in item and "tokens_per_second" not in item for item in samples)
    assert [
        event["params"]["namespace"]
        for event in chunks
        if event["method"] == "custom" and event["params"]["data"].get("name") == "usage"
    ] == [[], ["child"], []]
    result = metrics.finalize("completed")
    assert (result.prompt_tokens, result.completion_tokens, result.ttft_ms) == (27, 6, None)


@pytest.mark.parametrize("namespace", [[], ["worker-" + _PHONE]])
async def test_rejected_output_keeps_numeric_usage_without_recording_its_identifier(
    namespace: list[str],
) -> None:
    usage = {"input_tokens": 7, "output_tokens": 4, "total_tokens": 11}
    msg = {"type": "ai", "id": _PHONE, "content": "답변", "usage_metadata": usage}
    errors: list[StreamErrorRecord] = []
    msg_ids: list[str] = []
    billing: dict[str, Any] = {}
    metrics = RunMetricsAccumulator(started_at=0.0)
    chunks = await _stream(
        ProtocolAgent(
            [
                {
                    "type": "event",
                    "method": "messages",
                    "params": {"data": msg, "namespace": namespace},
                    "seq": 1,
                }
            ]
        ),
        output_policy=_POLICY,
        run_metrics=metrics,
        msg_id_sink=msg_ids,
        usage_sink=billing,
        error_sink=errors,
        cost_per_input_token=0.02,
        cost_per_output_token=0.05,
    )
    [error] = errors
    assert run_error_code(error.error, "stream_error") == GateReason.POLICY_BLOCKED.value
    assert error.error.__context__ is None
    result = metrics.finalize("failed").to_persistence_payload()
    assert result["completion_tokens"] == billing["completion_tokens"] == 4
    assert result["estimated_cost"] == billing["estimated_cost"] == 0.34
    assert _PHONE not in json.dumps(
        [chunks, result, msg_ids, billing, error.message, str(error.error)]
    )


@pytest.mark.parametrize(
    ("failure", "code"),
    [
        (RuntimeError("provider input " + _PHONE), "stream_error"),
        (MainInputLimitMissing(_PHONE), "moldy_input_limit_missing"),
        (MainInputLimitExceeded(_PHONE), "moldy_input_limit_exceeded"),
        (GateRejected(GateReason.DETECTOR_UNAVAILABLE), GateReason.DETECTOR_UNAVAILABLE.value),
    ],
)
async def test_failure_sink_never_forwards_provider_echo_or_traceback(
    failure: Exception, code: str
) -> None:
    class FailingProducer:
        async def astream_events(self, *_: Any, **__: Any) -> Any:
            raise failure from RuntimeError("original request " + _PHONE)

    errors: list[StreamErrorRecord] = []
    chunks = await _stream(FailingProducer(), output_policy=_POLICY, error_sink=errors)
    [error] = errors
    assert run_error_code(error.error, "stream_error") == code
    assert error.error.__context__ is None
    assert error.error.__cause__ is None
    assert error.error.__traceback__ is None
    assert _PHONE not in json.dumps([chunks, error.message, str(error.error), vars(error.error)])


@pytest.mark.parametrize(
    ("method", "data", "namespace", "expected"),
    [
        ("messages", {"type": "ai", "content": "현재 턴"}, [], True),
        ("values", {"messages": [{"type": "ai", "content": "이전 턴"}]}, [], True),
        ("messages", {"type": "ai", "content": "자식 턴"}, ["child"], True),
        ("messages", {"type": "tool", "content": "도구 결과"}, [], False),
        ("messages", {"type": "ai", "content": "", "tool_calls": [{"id": "x"}]}, [], False),
    ],
)
def test_server_ttft_preserves_its_existing_message_shape_contract(
    method: str, data: dict[str, Any], namespace: list[str], expected: bool
) -> None:
    event = stored_protocol_event(
        run_id=_RUN, thread_id=_THREAD, seq=1, method=method, data=data, namespace=namespace
    )
    assert event_has_model_content(event) is expected


def test_official_v3_visible_delta_does_not_start_the_existing_server_ttft_clock() -> None:
    entities = PublicChatEntities(_RUN, lambda _name, _id: True)
    shown = []
    observations = []
    for seq, data in enumerate(message_to_events(AIMessage(id="answer", content="보이는 답변"))):
        source = stored_protocol_event(
            run_id=_RUN, thread_id=_THREAD, seq=seq, method="messages", data=data
        )
        observations.append(event_has_model_content(source))
        shown.extend(
            f.delta
            for f in entities.project(source, owner=None)
            if isinstance(f, TextMessageContentEvent)
        )
    assert observations == [False] * 5
    assert "".join(shown) == "보이는 답변"


@pytest.mark.parametrize("with_values", [True, False])
async def test_idless_v3_finish_and_final_values_report_each_call_once(with_values: bool) -> None:
    messages = []
    usage = {"input_tokens": 9, "output_tokens": 2, "total_tokens": 11}
    for namespace, identity in (([], "first"), (["child"], "first"), ([], "last")):
        source = AIMessage(id=identity, content="한 번만 집계", usage_metadata=usage)
        sequence = list(message_to_events(source))
        assert sequence[-1]["event"] == "message-finish" and "id" not in sequence[-1]
        for part in sequence:
            messages.append(
                {
                    "type": "event",
                    "method": "messages",
                    "seq": len(messages) + 1,
                    "params": {"namespace": namespace, "data": part},
                }
            )
        if with_values:
            messages.append(_values(len(messages) + 1, source.model_dump(), *namespace))
    metrics = RunMetricsAccumulator(started_at=0.0)
    events = await _stream(ProtocolAgent(messages), output_policy=_POLICY, run_metrics=metrics)
    rows = [
        (tuple(e["params"]["namespace"]), e["params"]["data"]["payload"])
        for e in events
        if e["method"] == "custom" and e["params"]["data"]["name"] == "usage"
    ]
    assert sorted((scope, row["assistant_msg_id"]) for scope, row in rows) == [
        ((), "first"),
        ((), "last"),
        (("child",), "first"),
    ]
    assert all((row["prompt_tokens"], row["completion_tokens"]) == (9, 2) for _, row in rows)
    assert all(("ttft_ms" in row) == with_values for _, row in rows)
    assert events[-1]["params"]["data"]["event"] == "completed"
    result = metrics.finalize("completed")
    assert (result.prompt_tokens, result.completion_tokens) == (27, 6)
