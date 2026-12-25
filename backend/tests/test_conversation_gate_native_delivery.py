"""The live and durable event sinks must all receive the same checked output."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import Any, cast
from uuid import UUID, uuid4

import pytest

from app.agent_runtime.event_broker import EventBroker
from app.agent_runtime.langgraph_event_delivery import ProtocolEventDelivery
from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_protocol_event
from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD
from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence, run_fence_scope
from app.config import settings
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.egress import execution_output_policy
from app.conversation_gate.native_delivery import NativeOutputGate
from app.conversation_gate.policy import GatePolicy

_RUN = UUID("ddd00000-aaaa-4000-aaaa-000000000001")
_THREAD = UUID("ddd00000-aaaa-4000-aaaa-000000000002")
_TENANT = UUID("ddd00000-aaaa-4000-aaaa-000000000003")
_POLICY = GatePolicy(tenant_id=_TENANT, mode="enforce", prohibit_original=True)
_STAMP = "conversation_gate_version"
_ADDRESS = "fixture.output@example.invalid"
_PARTS = ("fixture.", "output@", "example.invalid")


def test_output_policy_uses_the_original_business_path_and_pinned_tenant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "conversation_gate_web_enabled", False)
    cfg = AgentConfig(
        provider="test",
        model_name="test",
        api_key=None,
        base_url=None,
        system_prompt="",
        tools_config=[],
        thread_id=str(_THREAD),
        org_context=OrgContext(org_id=uuid4(), tenant_id=_TENANT, user_id=uuid4()),
        conversation_gate=_POLICY,
    )
    assert execution_output_policy(cfg, "chat") is _POLICY
    channel = replace(cfg, run_path="channel")
    assert execution_output_policy(channel, "channel") is _POLICY
    assert execution_output_policy(channel, "api") is None
    assert execution_output_policy(cfg, "api") is None
    assert execution_output_policy(replace(cfg, run_path="schedule"), "chat") is None
    assert execution_output_policy(replace(cfg, conversation_gate=None), "chat") is None
    assert (
        execution_output_policy(
            replace(cfg, conversation_gate=replace(_POLICY, mode="off")), "chat"
        )
        is None
    )
    mismatched = replace(cfg, org_context=replace(cfg.org_context, tenant_id=uuid4()))
    with pytest.raises(GateRejected) as caught:
        execution_output_policy(mismatched, "chat")
    assert caught.value.reason == GateReason.INVALID_ADMISSION


def _event(seq: int, data: dict[str, Any]) -> StoredProtocolEvent:
    return stored_protocol_event(
        run_id=str(_RUN), thread_id=str(_THREAD), seq=seq, method="messages", data=data
    )


def _delta(seq: int, text: str) -> StoredProtocolEvent:
    return _event(
        seq,
        {"event": "content-block-delta", "index": 0, "delta": {"type": "text-delta", "text": text}},
    )


def _decode(chunk: str) -> dict[str, Any]:
    cursor, kind, payload = chunk.strip().splitlines()
    assert kind == "event: message"
    frame = json.loads(payload.removeprefix("data: "))
    assert frame["event_id"] == cursor.removeprefix("id: ")
    return frame


def _text(bodies: list[dict[str, Any]]) -> str:
    return "".join(
        body["delta"]["text"] for body in bodies if body.get("event") == "content-block-delta"
    )


class DeliveryCapture:
    def __init__(self, policy: GatePolicy | None = _POLICY) -> None:
        self.persisted: list[dict[str, Any]] = []
        self.trace: list[dict[str, object]] = []
        self.message_ids: list[str] = []
        self.broker = EventBroker(str(_RUN))
        self.delivery = ProtocolEventDelivery(
            run_id=str(_RUN),
            thread_id=str(_THREAD),
            output_policy=policy,
            broker=self.broker,
            trace_sink=self.trace,
            msg_id_sink=self.message_ids,
            persist_callback=self.persist,
        )

    async def persist(self, batch: list[dict[str, Any]]) -> None:
        self.persisted.extend(batch)

    async def send(self, event: StoredProtocolEvent) -> list[dict[str, Any]]:
        return [_decode(chunk) async for chunk in self.delivery.emit_chunks(event)]


@pytest.mark.parametrize("fenced", [False, True], ids=["buffered", "durable-before-broker"])
async def test_pinned_message_is_checked_before_all_event_sinks_and_reconnect(fenced: bool) -> None:
    fence = RunFence(
        _RUN,
        "worker-a",
        1,
        uuid4(),
        OrgContext(org_id=uuid4(), tenant_id=_TENANT, user_id=uuid4()),
        _THREAD,
    )
    with run_fence_scope(fence if fenced else None):
        capture = DeliveryCapture()
        frames = await capture.send(
            _event(0, {"event": "message-start", "role": "ai", "id": "answer"})
        )
        prefix = "The report is ready. " * 24
        shifted = await capture.send(_delta(1, prefix))
        assert _text([frame["params"]["data"] for frame in shifted]).startswith(
            "The report is ready."
        )
        if fenced:
            assert capture.persisted[-1]["id"] == capture.broker.last_event_id
        frames.extend(shifted)
        for seq, part in enumerate(_PARTS, 2):
            frames.extend(await capture.send(_delta(seq, part)))
        frames.extend(
            await capture.send(
                _event(
                    5,
                    {
                        "event": "content-block-finish",
                        "index": 0,
                        "content": {"type": "text", "text": prefix + _ADDRESS},
                    },
                )
            )
        )
        frames.extend(
            await capture.send(
                _event(
                    6,
                    {
                        "event": "message-finish",
                        "usage": {"input_tokens": 30, "output_tokens": 12, "total_tokens": 42},
                    },
                )
            )
        )
        await capture.delivery.close()

    cursors = [frame["event_id"] for frame in frames]
    seqs = [frame["seq"] for frame in frames]
    assert len(set(cursors)) == len(cursors)
    assert seqs == sorted(set(seqs))
    assert [row["upstream_event_id"] or row["id"] for row in capture.persisted] == cursors
    assert [row["seq"] for row in capture.persisted] == seqs
    assert capture.trace == capture.persisted
    assert all(row.get(_STAMP) == _POLICY.version for row in capture.persisted)
    assert capture.message_ids == ["answer"]
    broker_frames = [item["data"] async for item in capture.broker.subscribe()]
    assert broker_frames == frames
    assert [item["data"] async for item in capture.broker.subscribe(cursors[1])] == frames[2:]
    assert frames[-1]["params"]["data"]["usage_metadata"] == {
        "input_tokens": 30,
        "output_tokens": 12,
        "total_tokens": 42,
    }
    expected = prefix + "[이메일]"
    assert _text([frame["params"]["data"] for frame in frames]) == expected
    assert _text([row["data"] for row in capture.persisted]) == expected
    sinks = [frames, capture.persisted, capture.trace, broker_frames, capture.delivery.emitted]
    for sink in sinks:
        encoded = json.dumps(sink, ensure_ascii=False)
        assert all(part not in encoded for part in _PARTS)


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("run_id", str(_THREAD), GateReason.INVALID_ADMISSION),
        ("thread_id", str(_RUN), GateReason.INVALID_ADMISSION),
        ("upstream_event_id", _ADDRESS, GateReason.POLICY_BLOCKED),
        ("checkpoint_id", _ADDRESS, GateReason.POLICY_BLOCKED),
        ("upstream_event_id", f"{_RUN}:protocol:01012345678", GateReason.POLICY_BLOCKED),
        ("checkpoint_ns", _ADDRESS, GateReason.POLICY_BLOCKED),
    ],
)
async def test_rejected_event_envelope_cannot_reach_any_sink(
    field: str, value: str, reason: GateReason
) -> None:
    capture = DeliveryCapture()
    event = _event(1, {"event": "message-start", "role": "ai", "id": "answer"})
    with pytest.raises(GateRejected) as caught:
        await capture.send(cast(StoredProtocolEvent, {**event, field: value}))
    await capture.delivery.close()
    assert caught.value.reason == reason
    assert value not in str(caught.value)
    assert not capture.persisted and not capture.trace and not capture.message_ids
    assert not capture.delivery.emitted and capture.broker.published_count == 0


async def test_private_root_model_coordinate_is_absent_from_public_message() -> None:
    capture = DeliveryCapture()
    event = _event(1, {"type": "ai", "id": "answer", "content": "사용 가능한 메시지"})
    coordinate = "model:12345678-abcd-4851-b845-a01012345678"
    event["checkpoint_ns"] = coordinate
    [frame] = await capture.send(event)
    await capture.delivery.close()

    assert frame["params"]["data"]["content"] == "사용 가능한 메시지"
    assert frame["params"]["data"]["id"] == "answer"
    assert "checkpoint_ns" not in frame["params"]
    assert coordinate not in repr((capture.persisted, capture.trace, capture.delivery.emitted))
    assert event["checkpoint_ns"] == coordinate


async def test_required_detector_outage_withholds_message_and_its_identity() -> None:
    capture = DeliveryCapture(
        GatePolicy(tenant_id=_TENANT, mode="enforce", required_detector="kr_model")
    )
    with pytest.raises(GateRejected) as caught:
        await capture.send(_event(0, {"type": "ai", "id": "answer", "content": _ADDRESS}))
    await capture.delivery.close()
    assert caught.value.reason == GateReason.DETECTOR_UNAVAILABLE
    assert _ADDRESS not in str(caught.value)
    assert not capture.persisted and not capture.trace and not capture.message_ids
    assert not capture.delivery.emitted and capture.broker.published_count == 0


async def test_unpinned_run_keeps_legacy_wire_and_cannot_attest_its_own_output() -> None:
    capture = DeliveryCapture(policy=None)
    event = _event(0, {"type": "ai", "id": "answer", "content": _ADDRESS})
    forged = cast(StoredProtocolEvent, {**event, _STAMP: _POLICY.version})
    frames = await capture.send(forged)
    await capture.delivery.close()

    assert frames[0]["params"]["data"]["content"] == _ADDRESS
    assert capture.persisted[0]["data"]["content"] == _ADDRESS
    assert all(_STAMP not in row for row in [*capture.trace, *capture.persisted])
    assert [item["data"] async for item in capture.broker.subscribe()] == frames


async def test_checked_stream_preserves_run_secret_masking_across_deltas() -> None:
    capture = DeliveryCapture()
    first_half = "Violet marmalade. " * 11
    second_half = "Lavender mustard."
    introducer = "Public information. " * 20
    token = set_run_secrets([first_half + second_half])
    try:
        await capture.send(_event(0, {"event": "message-start", "role": "ai", "id": "answer"}))
        frames = await capture.send(_delta(1, introducer + first_half))
        assert "Violet" not in str(frames)
        frames.extend(await capture.send(_delta(2, second_half)))
        frames.extend(await capture.send(_event(3, {"event": "message-finish"})))
        await capture.delivery.close()
    finally:
        reset_run_secrets(token)
    assert (
        _text([frame["params"]["data"] for frame in frames])
        == introducer + REDACTED_SENSITIVE_FIELD
    )
    assert "Violet" not in str(capture.persisted)
    assert "Lavender" not in str(capture.trace)


async def test_checked_cursor_cannot_export_injected_secret_outside_event_body() -> None:
    capture = DeliveryCapture()
    synthetic_value = "canary-mustard-sample"
    event = _event(0, {"type": "ai", "id": "answer", "content": "Hello."})
    event["upstream_event_id"] = synthetic_value
    token = set_run_secrets([synthetic_value])
    try:
        with pytest.raises(GateRejected) as caught:
            await capture.send(event)
        await capture.delivery.close()
    finally:
        reset_run_secrets(token)
    assert synthetic_value not in str(caught.value)
    assert not capture.persisted and not capture.trace and not capture.message_ids
    assert not capture.delivery.emitted and capture.broker.published_count == 0


async def test_reused_upstream_cursors_remain_distinct_from_generated_cursors() -> None:
    capture = DeliveryCapture()
    repeated = f"{_RUN}:continued:1"
    for seq in range(2):
        event = _event(seq, {"type": "ai", "id": f"answer-{seq}", "content": "Ready."})
        event["upstream_event_id"] = repeated
        await capture.send(event)
    await capture.delivery.close()

    replay = [item async for item in capture.broker.subscribe()]
    assert len(replay) == 2
    assert replay[0]["id"] != replay[1]["id"]
    assert [item async for item in capture.broker.subscribe(replay[0]["id"])] == replay[1:]


async def test_same_message_id_interleaved_across_root_and_child_namespaces_isolated() -> None:
    capture = DeliveryCapture()
    namespace = ["tools:task-a", "model:review"]
    shared = {"event": "message-start", "role": "ai", "id": "shared-answer"}

    async def child(event: StoredProtocolEvent) -> None:
        event["namespace"] = namespace
        await capture.send(event)

    await capture.send(_event(0, shared))
    await child(_event(1, shared))
    await capture.send(_delta(2, "Root: fixture."))
    await child(_delta(3, "Child: fixture."))
    await capture.send(_delta(4, "output@example.invalid"))
    await child(_delta(5, "output@example.invalid"))
    await child(_event(6, {"event": "message-finish"}))
    await capture.send(_event(7, {"event": "message-finish"}))
    await child(_event(8, {"type": "ai", "id": "child-only", "content": "Complete."}))
    await capture.delivery.close()

    frames = [item["data"]["params"] async for item in capture.broker.subscribe()]
    for scope, expected in (([], "Root: [이메일]"), (namespace, "Child: [이메일]")):
        assert _text([frame["data"] for frame in frames if frame["namespace"] == scope]) == expected
        assert (
            _text([row["data"] for row in capture.persisted if row["namespace"] == scope])
            == expected
        )
    assert capture.message_ids == ["shared-answer"]
    assert _ADDRESS not in json.dumps([capture.trace, frames])


async def test_sensitive_child_namespace_rejected_before_any_output() -> None:
    capture = DeliveryCapture()
    event = _event(0, {"type": "ai", "id": "child-only", "content": "Complete."})
    event["namespace"] = ["tools:delegate", _ADDRESS]
    with pytest.raises(GateRejected) as caught:
        await capture.send(event)
    await capture.delivery.close()
    assert caught.value.reason == GateReason.POLICY_BLOCKED
    assert not capture.persisted and not capture.message_ids and not capture.trace
    assert not capture.delivery.emitted and capture.broker.published_count == 0


_CHILD = "tools:16614578-56fa-4001-bfb0-7c162070e83f"


async def test_graph_steps_and_checkpoints_that_look_like_numbers_are_delivered() -> None:
    capture = DeliveryCapture()
    event = _event(0, {"type": "ai", "id": "answer", "content": "Complete."})
    event["namespace"] = [_CHILD]
    event["checkpoint_id"] = "1f2003e4-1654-6546-8006-2eb47abeb1ca"

    await capture.send(event)
    await capture.delivery.close()

    [row] = capture.persisted
    assert row["namespace"] == [_CHILD]


async def test_a_team_member_that_ends_leaves_the_agents_own_message_open() -> None:
    gate = NativeOutputGate(
        replace(_POLICY, surface="web_chat"), run_id=str(_RUN), thread_id=str(_THREAD)
    )
    await gate.project(_event(0, {"event": "message-start", "role": "ai", "id": "answer"}))
    await gate.project(_delta(1, _PARTS[0]))
    ended = stored_protocol_event(
        run_id=str(_RUN),
        thread_id=str(_THREAD),
        seq=2,
        method="lifecycle",
        data={"event": "completed", "namespace": [_CHILD]},
    )

    [passed] = await gate.project(ended)
    assert passed["method"] == "lifecycle"
    await gate.project(_delta(3, _PARTS[1] + _PARTS[2]))
    finished = await gate.project(_event(4, {"event": "message-finish"}))

    assert _text([row["data"] for row in finished]) == "[이메일]"


@pytest.mark.parametrize("retried", [False, True])
@pytest.mark.parametrize("ending", ["completed", "failed"])
async def test_team_members_that_ended_do_not_count_against_the_next_one(
    ending: str, retried: bool
) -> None:
    """The end of a delegation names its step, not the number of the attempt that answered."""
    gate = NativeOutputGate(
        replace(_POLICY, surface="web_chat"), run_id=str(_RUN), thread_id=str(_THREAD)
    )
    for number in range(40):
        member = f"tools:16614578-56fa-4001-bfb0-{number:012x}"
        reply = _event(3 * number, {"type": "ai", "id": f"answer-{number}", "content": "Complete."})
        reply["namespace"] = [member, "1"] if retried else [member]
        assert await gate.project(reply)
        ended = stored_protocol_event(
            run_id=str(_RUN),
            thread_id=str(_THREAD),
            seq=3 * number + 1,
            method="lifecycle",
            data={"event": ending, "namespace": [member]},
        )
        assert await gate.project(ended)


async def test_an_attempt_cut_off_midway_does_not_stop_the_one_that_answered() -> None:
    gate = NativeOutputGate(
        replace(_POLICY, surface="web_chat"), run_id=str(_RUN), thread_id=str(_THREAD)
    )
    cut_off = _event(0, {"event": "message-start", "role": "ai", "id": "first"})
    answered = _event(1, {"type": "ai", "id": "second", "content": "Complete."})
    cut_off["namespace"], answered["namespace"] = [_CHILD], [_CHILD, "1"]
    await gate.project(cut_off)
    await gate.project(answered)
    ended = stored_protocol_event(
        run_id=str(_RUN),
        thread_id=str(_THREAD),
        seq=2,
        method="lifecycle",
        data={"event": "completed", "namespace": [_CHILD]},
    )

    [passed] = await gate.project(ended)

    assert passed["method"] == "lifecycle"
