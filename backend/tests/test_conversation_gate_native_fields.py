from __future__ import annotations

import json
from dataclasses import replace
from typing import Literal
from uuid import UUID

import pytest

from app.agent_runtime.langgraph_event_projection import project_stable_event
from app.agent_runtime.protocol_events import StoredProtocolEvent, stored_protocol_event
from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD
from app.agent_runtime.recovery_stream import recovery_output_started, state_output_proof
from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.native_fields import protect_native_fields
from app.conversation_gate.policy import CompanyMinimum, GatePolicy
from app.schemas.conversation_graph_input import STEER_INPUT_MARKER
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

pytestmark = pytest.mark.asyncio

_RUN = "c867444c-f21a-43cc-bfac-eb074a8bf208"
_POLICY = GatePolicy(tenant_id=UUID("438dcd27-a632-4821-af05-c62d3a080843"), mode="enforce")
_CONTACT = "sample@invalid.test"


def _event(method: str, data: object) -> StoredProtocolEvent:
    return stored_protocol_event(method=method, data=data, seq=3, run_id=_RUN, thread_id="thread")


@pytest.mark.parametrize("method", ["values", "updates"])
async def test_state_reassembles_block_text_before_egress_and_retains_message_ids(
    method: str,
) -> None:
    state = {
        "messages": [
            {"id": "input-id", "type": "human", "content": "A question."},
            {
                "id": "assistant-id",
                "type": "ai",
                "content": [
                    {"type": "text", "text": "Contact sample@"},
                    {"type": "text", "text": "invalid.test privately."},
                ],
                "response_metadata": {"raw": "provider-side-copy"},
            },
        ],
        "files": {"private-name": {"content": "a file body"}},
    }
    event = _event(method, state if method == "values" else {"node": "model", "values": state})

    (result,) = await protect_native_fields(event, _POLICY)

    encoded = json.dumps(result["data"])
    assert all(
        text in encoded for text in ("input-id", "assistant-id", "A question.", "privately.")
    )
    assert all(
        text not in encoded
        for text in ("sample@", "invalid.test", "provider-side-copy", "private-name", "a file body")
    )
    assert recovery_output_started(result)
    assert result["seq"] == event["seq"]


@pytest.mark.parametrize("method", ["values", "updates"])
async def test_state_does_not_publish_an_incomplete_assistant_chunk(method: str) -> None:
    fragment = "Contact sample@"
    state = {"messages": [{"id": "answer", "type": "AIMessageChunk", "content": fragment}]}
    event = _event(method, state if method == "values" else {"node": "model", "values": state})

    with pytest.raises(GateRejected) as exc:
        await protect_native_fields(event, _POLICY)

    assert exc.value.reason == GateReason.UNSUPPORTED_FIELD
    assert fragment not in str(exc.value)


_CALL = {"id": "call_a", "name": "save_note", "args": {"title": "note"}}
_WEB = replace(_POLICY, surface="web_chat")


@pytest.mark.parametrize(
    "thinking",
    [
        {"type": "reasoning", "reasoning": _CONTACT, "extras": {"signature": _CONTACT}},
        {"type": "non_standard", "value": {"type": "redacted_thinking", "data": _CONTACT}},
        {"type": "thinking", "thinking": _CONTACT, "signature": _CONTACT},
        {"type": "redacted_thinking", "data": _CONTACT},
        {"type": "reasoning", "summary": [{"type": "summary_text", "text": _CONTACT}]},
    ],
    ids=["streamed", "streamed-redacted", "whole", "whole-redacted", "summary"],
)
@pytest.mark.parametrize(
    ("rest", "calls", "shown"),
    [
        ([], [], ""),
        ([{"type": "text", "text": "Saved."}], [], "Saved."),
        ([{"type": "tool_call", **_CALL}], [_CALL], [{"type": "tool_call", "id": "call_a"}]),
        ([{"type": "tool_use", **_CALL}], [_CALL], [{"type": "tool_call", "id": "call_a"}]),
        (
            [{"type": "function_call", "id": "fc_a", "call_id": "call_a", "arguments": _CONTACT}],
            [_CALL],
            [{"type": "tool_call", "id": "call_a"}],
        ),
    ],
    ids=["alone", "text", "call", "claude-call", "openai-call"],
)
async def test_state_leaves_out_the_thinking_of_a_saved_answer(
    thinking: dict[str, object], rest: list[object], calls: list[object], shown: object
) -> None:
    answer = {"id": "answer", "type": "ai", "content": [thinking, *rest], "tool_calls": calls}

    (result,) = await protect_native_fields(_event("values", {"messages": [answer]}), _WEB)

    assert result["data"]["messages"][0]["content"] == shown
    assert _CONTACT not in json.dumps(result)


@pytest.mark.parametrize(
    ("kind", "block"),
    [
        ("ai", {"type": "unknown", "text": "x"}),
        ("ai", {"type": "non_standard", "value": {"type": "unknown"}}),
        ("ai", {"type": "tool_use", "id": "call_b"}),
        ("ai", {"type": "function_call", "id": "call_a", "call_id": "call_b"}),
        ("ai", {"type": "tool_call"}),
        ("human", {"type": "thinking", "thinking": "x"}),
    ],
    ids=["unknown", "wrapped", "claude-call", "openai-call", "call-without-id", "question"],
)
async def test_state_still_refuses_a_block_that_nothing_accounts_for(
    kind: str, block: dict[str, object]
) -> None:
    calls = [_CALL] if kind == "ai" else []
    message = {"id": "saved", "type": kind, "content": [block], "tool_calls": calls}

    with pytest.raises(GateRejected) as refused:
        await protect_native_fields(_event("values", {"messages": [message]}), _WEB)

    assert refused.value.reason == GateReason.UNSUPPORTED_FIELD


async def test_state_tool_receipt_keeps_recovery_identity_without_argument_or_result() -> None:
    call = {"id": "call-reader", "name": "search", "args": {"query": _CONTACT}}
    state = _event(
        "values",
        {
            "messages": [
                {"id": "user-a", "type": "human", "content": "Find the sample."},
                {
                    "id": "assistant-a",
                    "type": "ai",
                    "content": [{"type": "tool_call", **call}],
                    "tool_calls": [call],
                },
                {"id": "tool-a", "type": "tool", "content": _CONTACT, "tool_call_id": call["id"]},
            ]
        },
    )

    (projected,) = await protect_native_fields(state, _POLICY)

    call_ids: set[str] = set()
    assert not state_output_proof(projected["data"], call_ids)
    assert call_ids == {call["id"]}
    assert _CONTACT not in json.dumps(projected)


@pytest.mark.parametrize(
    ("blocks", "bound_values", "private"),
    [
        (["Report cedar-", "monthstone."], ["cedar-monthstone"], "cedar-monthstone"),
        (["Report pass", "word=sample-secret."], [], "sample-secret"),
    ],
)
async def test_state_reapplies_existing_redaction_when_blocks_form_a_protected_value(
    blocks: list[str], bound_values: list[str], private: str
) -> None:
    event = _event(
        "values",
        {
            "messages": [
                {
                    "id": "assistant",
                    "type": "ai",
                    "content": [{"type": "text", "text": block} for block in blocks],
                }
            ],
        },
    )
    token = set_run_secrets(bound_values)
    try:
        wire = project_stable_event(event, next_seq=event["seq"]).wire_event
        (result,) = await protect_native_fields(wire, _POLICY)
    finally:
        reset_run_secrets(token)

    body = result["data"]["messages"][0]["content"]
    assert body.startswith("Report ")
    assert REDACTED_SENSITIVE_FIELD in body
    assert private not in body


async def test_fallback_updates_preserve_model_state_and_withhold_dynamic_node_names() -> None:
    fallback = _event(
        "updates",
        {
            "before_model": None,
            _CONTACT: {
                "messages": [{"id": "assistant", "type": "ai", "content": f"Owner {_CONTACT}."}]
            },
        },
    )
    (result,) = await protect_native_fields(fallback, _POLICY)
    assert recovery_output_started(result)
    encoded = json.dumps(result["data"])
    assert "assistant" in encoded and "Owner" in encoded
    assert _CONTACT not in encoded


@pytest.mark.parametrize("method", ["values", "updates"])
async def test_state_checks_mandatory_block_before_masking_a_known_value(method: str) -> None:
    source = {"messages": [{"type": "ai", "content": ["Contact sample@", "invalid.test."]}]}
    data = {"values": source} if method == "updates" else source
    minimum = CompanyMinimum("egress", ("common",), ("EMAIL",), "block")
    policy = replace(_POLICY, mode="observe", minimums=(minimum,))
    token = set_run_secrets({_CONTACT})
    try:
        with pytest.raises(GateRejected) as exc:
            await protect_native_fields(_event(method, data), policy)
    finally:
        reset_run_secrets(token)
    assert exc.value.reason == GateReason.POLICY_BLOCKED
    assert _CONTACT not in str(exc.value)


async def test_state_holds_sensitive_identity_and_masks_split_internal_path() -> None:
    turn = {"id": "private-source-id", "type": "ai", "content": ["/large_tool_", "results/file"]}
    state = _event("values", {"messages": [turn]})
    token = set_run_secrets({"private-source-id"})
    try:
        with pytest.raises(GateRejected) as exc:
            await protect_native_fields(state, _POLICY)
        assert exc.value.reason is GateReason.POLICY_BLOCKED
    finally:
        reset_run_secrets(token)
    (result,) = await protect_native_fields(state, _POLICY)
    content = result["data"]["messages"][0]["content"]
    assert content == "internal_reference_redacted"


async def test_human_steer_in_state_keeps_prior_turn_recovery_evidence() -> None:
    event = _event(
        "values",
        {
            "messages": [
                {"type": "human", "id": "question", "content": "Start."},
                {"type": "ai", "id": "answer", "content": "Published output."},
                {
                    "type": "human",
                    "id": "steer",
                    "content": "Give more detail.",
                    "response_metadata": {STEER_INPUT_MARKER: True, "private_debug": _CONTACT},
                },
            ]
        },
    )
    (result,) = await protect_native_fields(event, _POLICY)
    assert recovery_output_started(result)
    assert _CONTACT not in json.dumps(result)


@pytest.mark.parametrize("phase", ["tool-started", "tool-finished"])
async def test_tool_phases_keep_call_identity_and_withhold_unclassified_body(phase: str) -> None:
    data = {
        "event": phase,
        "tool_call_id": "call-a",
        "name": "lookup",
        "args": {"query": "tool input body"},
        "result": {"output": "tool output body"},
        "content": "native tool result body",
        "private_extension": "tool-private-extension",
    }
    (projected,) = await protect_native_fields(_event("tools", data), _POLICY)

    assert projected["data"]["event"] == phase
    assert projected["data"]["tool_call_id"] == "call-a"
    if phase == "tool-finished":
        assert projected["data"]["content"] == ""
    assert all(
        text not in json.dumps(projected)
        for text in (
            "tool input body",
            "tool output body",
            "native tool result body",
            "tool-private-extension",
        )
    )


def _usage(**extra: object) -> StoredProtocolEvent:
    return _event(
        "custom",
        {
            "name": "usage",
            "payload": {
                "run_id": _RUN,
                "assistant_msg_id": "assistant-a",
                "prompt_tokens": 11,
                "completion_tokens": 5,
                "cache_read_tokens": 3,
                "cache_creation_tokens": 1,
                "ttft_ms": 18.5,
                "generation_ms": 100.0,
                "tokens_per_second": 61.35,
                "estimated_cost": 0.004,
                **extra,
            },
        },
    )


async def test_web_engine_error_keeps_the_failed_call_but_no_provider_payload() -> None:
    policy = GatePolicy(tenant_id=_POLICY.tenant_id, mode="enforce", surface="web_chat")
    event = _event(
        "tools",
        {
            "event": "tool-error",
            "tool_call_id": "call-office",
            "message": f"Request failed for {_CONTACT}",
            "output": {"content": _CONTACT},
            "status": "success",
            "code": "untrusted",
        },
    )
    (result,) = await protect_native_fields(event, policy)
    assert result["data"] == {"event": "tool-error", "tool_call_id": "call-office", "message": ""}
    assert _CONTACT not in json.dumps(result)
    assert await protect_native_fields(result, policy) == [result]


@pytest.mark.parametrize("invalid", [None, "", _CONTACT, "x" * 256])
async def test_web_engine_error_rechecks_the_call_identity(invalid: str | None) -> None:
    policy = GatePolicy(tenant_id=_POLICY.tenant_id, mode="enforce", surface="web_chat")
    event = _event("tools", {"event": "tool-error", "tool_call_id": invalid, "message": _CONTACT})
    with pytest.raises(GateRejected):
        await protect_native_fields(event, policy)


async def test_unclassified_web_tool_events_still_reject_the_entire_payload() -> None:
    policy = GatePolicy(tenant_id=_POLICY.tenant_id, mode="enforce", surface="web_chat")
    event = _event("tools", {"event": "tool-output-delta", "tool_call_id": "call-office"})
    with pytest.raises(GateRejected) as exc:
        await protect_native_fields(event, policy)
    assert exc.value.reason == GateReason.UNSUPPORTED_FIELD


async def test_failed_native_tool_keeps_status_without_error_body() -> None:
    event = _event(
        "tools",
        {
            "event": "tool-finished",
            "tool_call_id": "call-a",
            "output": {"tool_call_id": "call-a", "status": "error", "content": _CONTACT},
        },
    )
    (result,) = await protect_native_fields(event, _POLICY)
    assert result["data"]["status"] == "error"
    assert _CONTACT not in json.dumps(result)


async def test_usage_keeps_attributed_counts_cost_and_timing_without_free_metadata() -> None:
    (result,) = await protect_native_fields(_usage(debug=_CONTACT), _POLICY)
    assert result["data"] == _usage()["data"]


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("prompt_tokens", True),
        ("cache_read_tokens", -1),
        ("completion_tokens", "2"),
        ("ttft_ms", float("nan")),
        ("estimated_cost", float("inf")),
        ("run_id", "a-different-run"),
        ("assistant_msg_id", _CONTACT),
    ],
)
async def test_invalid_usage_cannot_become_a_persisted_numeric_receipt(
    field: str, value: object
) -> None:
    with pytest.raises(GateRejected):
        await protect_native_fields(_usage(**{field: value}), _POLICY)


@pytest.mark.parametrize("method", ["lifecycle", "error"])
async def test_failed_run_retains_fixed_reason_without_echoing_provider_error(method: str) -> None:
    error = {"message": f"provider failed for {_CONTACT}", "code": GateReason.TIMEOUT.value}
    data = {"event": "failed", "error": error} if method == "lifecycle" else error
    (result,) = await protect_native_fields(_event(method, data), _POLICY)

    body = result["data"]["error"] if method == "lifecycle" else result["data"]
    assert body["code"] == GateReason.TIMEOUT.value
    assert "provider failed" not in body["message"]
    assert _CONTACT not in json.dumps(result)


@pytest.mark.parametrize("method", ["metadata", "checkpoints", "tasks"])
async def test_optional_diagnostics_withhold_state_and_dynamic_keys(method: str) -> None:
    event = _event(method, {"metadata": {_CONTACT: "private detail"}, "state": _CONTACT})
    result = await protect_native_fields(event, _POLICY)
    serialized = json.dumps(result)
    assert _CONTACT not in serialized
    assert "private detail" not in serialized


async def test_unsupported_custom_has_fixed_body_free_failure() -> None:
    with pytest.raises(GateRejected) as exc:
        await protect_native_fields(
            _event("custom", {"name": "unreviewed", "payload": {"comment": _CONTACT}}), _POLICY
        )
    assert exc.value.reason == GateReason.UNSUPPORTED_FIELD
    assert _CONTACT not in str(exc.value)


async def test_required_detector_failure_never_releases_state_text() -> None:
    event = _event("values", {"messages": [{"id": "a", "type": "ai", "content": _CONTACT}]})
    with pytest.raises(GateRejected) as exc:
        await protect_native_fields(event, replace(_POLICY, required_detector="kr_model"))
    assert exc.value.reason == GateReason.DETECTOR_UNAVAILABLE
    assert _CONTACT not in str(exc.value)


async def test_block_action_classifies_complete_state_before_returning_earlier_message() -> None:
    event = _event(
        "values",
        {
            "messages": [
                {"id": "user-safe", "type": "human", "content": "A question."},
                {
                    "id": "assistant-answer",
                    "type": "ai",
                    "content": [
                        {"type": "text", "text": "Contact sample"},
                        {"type": "text", "text": "@invalid.test."},
                    ],
                },
            ]
        },
    )
    with pytest.raises(GateRejected) as exc:
        await protect_native_fields(event, replace(_POLICY, action="block"))
    assert exc.value.reason == GateReason.POLICY_BLOCKED


async def test_state_text_blocks_share_one_byte_limit() -> None:
    half = "가" * (MAX_QUEUE_INPUT_BYTES // 6 + 1)
    event = _event(
        "values",
        {
            "messages": [
                {
                    "id": "assistant",
                    "type": "ai",
                    "content": [{"type": "text", "text": half}] * 2,
                }
            ]
        },
    )
    with pytest.raises(GateRejected) as exc:
        await protect_native_fields(event, _POLICY)
    assert exc.value.reason == GateReason.LIMIT_EXCEEDED


@pytest.mark.parametrize("method", ["values", "updates"])
async def test_tool_history_reads_only_random_uuids_as_ids_of_the_run(
    method: str,
) -> None:
    ident = "82e5f813-c579-409d-b322-edef0a98dd7c"
    message = {"type": "tool", "id": ident, "tool_call_id": ident, "content": _CONTACT}

    def event(msg: dict[str, str]) -> StoredProtocolEvent:
        state = {"messages": [msg]}
        return _event(method, state if method == "values" else {"node": "model", "values": state})

    (projected,) = await protect_native_fields(event(message), _POLICY)
    assert ident in json.dumps(projected) and _CONTACT not in json.dumps(projected)
    for invalid in (
        {**message, "tool_call_id": f"call-{ident}"},
        {**message, "tool_call_id": _CONTACT},
        {**message, "type": "human"},
        {**message, "id": _CONTACT},
    ):
        with pytest.raises(GateRejected) as rejected:
            await protect_native_fields(event(invalid), _POLICY)
        assert rejected.value.reason == GateReason.POLICY_BLOCKED


_GRAPH_SLOT = "262663d89735babbdec0632251285bd1"


@pytest.mark.parametrize("field", ["__interrupt__", "interrupts"])
async def test_web_state_preserves_graph_slot_but_checks_identical_text(field: str) -> None:
    policy = replace(_POLICY, surface="web_chat")
    slot = {"id": _GRAPH_SLOT, "value": {"question": _GRAPH_SLOT}}
    (stored,) = await protect_native_fields(_event("values", {field: [slot]}), policy)
    [projected] = stored["data"][field]
    assert projected["id"] == _GRAPH_SLOT
    assert projected["value"]["question"] != _GRAPH_SLOT
    with pytest.raises(GateRejected):
        await protect_native_fields(
            _event("values", {field: [slot]}), replace(policy, action="block")
        )


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_web_ask_user_keeps_only_matching_graph_slot_references(
    action: Literal["redact", "block"],
) -> None:
    policy = replace(_POLICY, surface="web_chat", action=action)
    data = {
        "namespace": [],
        "interrupt_id": _GRAPH_SLOT,
        "payload": {
            "interrupt_id": _GRAPH_SLOT,
            "action_requests": [
                {"name": "ask_user", "type": "tool_call", "id": _GRAPH_SLOT, "args": {}}
            ],
        },
    }
    (stored,) = await protect_native_fields(_event("input.requested", data), policy)
    assert stored["data"] == data
    with pytest.raises(GateRejected):
        await protect_native_fields(
            _event("input.requested", {**data, "interrupt_id": _CONTACT}), policy
        )
    with pytest.raises(GateRejected):
        await protect_native_fields(
            _event("input.requested", {**data, "namespace": ["child"]}), policy
        )


_CHILD = ["tools:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351"]


@pytest.mark.parametrize("outer", [[], _CHILD], ids=["root event", "child event"])
async def test_a_team_members_question_keeps_the_place_it_was_asked(outer: list[str]) -> None:
    policy = replace(_POLICY, surface="web_chat")
    action = {"name": "lookup", "args": {"topic": _CONTACT}}
    data = {
        "namespace": _CHILD,
        "interrupt_id": _GRAPH_SLOT,
        "payload": {"interrupt_id": _GRAPH_SLOT, "action_requests": [action]},
    }
    event = _event("input.requested", data)
    event["namespace"] = outer

    (stored,) = await protect_native_fields(event, policy)

    assert stored["data"]["namespace"] == _CHILD
    [asked] = stored["data"]["payload"]["action_requests"]
    assert asked["name"] == "lookup" and asked["args"] == {"topic": "[이메일]"}


@pytest.mark.parametrize(
    ("outer", "inner"),
    [
        (_CHILD, ["tools:15f7a82c-2dea-4c37-8d1f-9e00129f8351"]),
        ([], ["model:8e0c1f6a-2dea-4c37-8d1f-9e00129f8351"]),
        ([], ["tools:task-a"]),
        ([], [f"tools:{_CONTACT}"]),
        ([], _CHILD * 17),
    ],
)
async def test_a_question_from_an_unknown_place_is_refused(
    outer: list[str], inner: list[str]
) -> None:
    policy = replace(_POLICY, surface="web_chat")
    payload = {"interrupt_id": _GRAPH_SLOT, "action_requests": [{"name": "lookup", "args": {}}]}
    data = {"namespace": inner, "interrupt_id": _GRAPH_SLOT, "payload": payload}
    with pytest.raises(GateRejected):
        await protect_native_fields({**_event("input.requested", data), "namespace": outer}, policy)


async def test_a_team_members_progress_keeps_only_its_place_and_its_call() -> None:
    policy = replace(_POLICY, surface="web_chat")
    cause = {"type": "toolCall", "tool_call_id": "task-1"}
    data = {"event": "started", "namespace": _CHILD, "graph_name": _CONTACT, "cause": cause}

    (stored,) = await protect_native_fields(_event("lifecycle", data), policy)

    assert stored["data"] == {"event": "started", "namespace": _CHILD, "cause": cause}
    for broken in (
        {**data, "namespace": [_CONTACT]},
        {**data, "cause": {**cause, "tool_call_id": _CONTACT}},
    ):
        with pytest.raises(GateRejected):
            await protect_native_fields(_event("lifecycle", broken), policy)
    with pytest.raises(GateRejected):
        await protect_native_fields(_event("lifecycle", data), replace(policy, surface="room_text"))


async def test_web_request_checks_unrelated_ids_arguments_and_private_slots() -> None:
    policy = replace(_POLICY, surface="web_chat")
    data = {
        "interrupt_id": _GRAPH_SLOT,
        "payload": {
            "interrupt_id": _GRAPH_SLOT,
            "action_requests": [
                {
                    "name": "other",
                    "type": "tool_call",
                    "id": _GRAPH_SLOT,
                    "args": {"id": _GRAPH_SLOT},
                }
            ],
        },
    }
    event = _event("input.requested", data)
    (stored,) = await protect_native_fields(event, policy)
    [call] = stored["data"]["payload"]["action_requests"]
    assert call["id"] != _GRAPH_SLOT
    assert call["args"]["id"] != _GRAPH_SLOT
    token = set_run_secrets((_GRAPH_SLOT,))
    try:
        with pytest.raises(GateRejected):
            await protect_native_fields(event, policy)
    finally:
        reset_run_secrets(token)
