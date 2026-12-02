from typing import Any

import pytest

from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_protocol_event
from app.agent_runtime.protocol_usage import collect_protocol_usage_event
from app.agent_runtime.run_metrics import RunMetricsAccumulator, event_has_model_content

_INT4_MAX = 2**31 - 1


def _sample(message_id: str, **usage: Any) -> StoredProtocolEvent:
    return stored_protocol_event(
        run_id="run",
        thread_id="thread",
        method="messages",
        seq=1,
        data={"id": message_id, "type": "ai", "content": "answer", "usage_metadata": usage},
    )


def _collect(event: StoredProtocolEvent, sink: dict[str, Any]) -> StoredProtocolEvent | None:
    reported, _ = collect_protocol_usage_event(
        event,
        next_seq=1,
        seen_keys=set(),
        usage_sink=sink,
        cost_per_input_token=None,
        cost_per_output_token=None,
        bounded_usage=True,
    )
    return reported


@pytest.mark.parametrize(
    "invalid",
    [
        {"input_tokens": _INT4_MAX, "output_tokens": 1},
        {"input_tokens": 3, "output_tokens": 2, "cache_read_tokens": 2**32},
        {"input_tokens": float("inf"), "output_tokens": 1},
        {"input_tokens": "123", "output_tokens": 1},
        {"input_tokens": True, "output_tokens": 1},
    ],
)
def test_unstorable_counts_leave_last_measured_usage_and_terminal_metrics(invalid: dict) -> None:
    metrics = RunMetricsAccumulator(started_at=None)
    metrics.protect_producer_metrics()
    good = _sample("previous", input_tokens=7, output_tokens=3)
    bad = _sample("bad", **invalid)
    sink: dict[str, Any] = {}
    assert _collect(good, sink) is not None
    assert _collect(bad, sink) is None
    assert event_has_model_content(bad, bounded_usage=True)
    assert (sink["prompt_tokens"], sink["completion_tokens"]) == (7, 3)
    metrics.observe(good)
    metrics.observe(bad)
    snapshot = metrics.finalize("failed")
    assert not snapshot.usage_complete
    assert (snapshot.prompt_tokens, snapshot.completion_tokens) == (7, 3)


@pytest.mark.parametrize("cost", [float("inf"), float("nan"), 10**400, 9_999.9999995, True])
def test_unstorable_or_missing_cost_is_unknown_without_losing_tokens(cost: Any) -> None:
    metrics = RunMetricsAccumulator(started_at=None)
    metrics.protect_producer_metrics()
    event = _sample("answer", input_tokens=7, output_tokens=3, estimated_cost=cost)
    sink: dict[str, Any] = {"estimated_cost": 0.25}
    sample = _collect(event, sink)
    assert sample is not None
    assert "estimated_cost" not in sink
    assert "estimated_cost" not in sample["data"]["payload"]
    metrics.observe(event)
    snapshot = metrics.finalize("completed")
    assert snapshot.estimated_cost is None
    assert (snapshot.prompt_tokens, snapshot.completion_tokens) == (7, 3)


def test_merged_private_and_live_usage_cannot_overflow_billing_ledger() -> None:
    metrics = RunMetricsAccumulator(started_at=None)
    event = _sample("restored", input_tokens=_INT4_MAX - 6, output_tokens=3, estimated_cost=6000)
    metrics.observe(event)  # Recovery can restore a measured checkpoint before stream setup.
    metrics.protect_producer_metrics()
    metrics.observe(event)
    metrics.record_private_model_usage(
        "internal", {"usage_metadata": {"input_tokens": 2, "output_tokens": 1, "cost_usd": 6000}}
    )
    assert metrics.snapshot().estimated_cost is None
    assert metrics.snapshot().usage_complete
    metrics.observe(_sample("next", input_tokens=1, output_tokens=1))
    totals = metrics.finalize("failed")
    assert not totals.usage_complete
    assert (totals.prompt_tokens, totals.completion_tokens) == (_INT4_MAX - 4, 4)
