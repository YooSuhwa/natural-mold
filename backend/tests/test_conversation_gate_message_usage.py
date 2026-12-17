from __future__ import annotations

from typing import Any
from uuid import uuid4

import pytest
from ag_ui.core import TokenUsage
from langchain_core.language_models._compat_bridge import chunks_to_events
from langchain_core.messages import AIMessageChunk
from langchain_core.outputs import ChatGenerationChunk

from app.agent_runtime.ag_ui_v1_usage import RunUsage
from app.agent_runtime.protocol_usage_normalization import usage_candidate_from_mapping
from app.agent_runtime.run_secrets import reset_run_secrets, set_run_secrets
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.message_usage import checked_usage_fields
from app.conversation_gate.policy import GatePolicy

pytestmark = pytest.mark.asyncio


async def test_v3_stream_preserves_terminal_usage_and_only_checked_provider_labels() -> None:
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce")
    collector = RunUsage()
    chunk = AIMessageChunk(
        content="",
        response_metadata={
            "model_provider": "openai",
            "model_name": "gpt-test",
            "untrusted": "provider-private",
        },
        usage_metadata={
            "input_tokens": 12,
            "output_tokens": 4,
            "total_tokens": 16,
            "input_token_details": {"cache_read": 3, "cache_creation": 1},
            "output_token_details": {"reasoning": 2},
        },
    )
    for data in chunks_to_events(iter([ChatGenerationChunk(message=chunk)])):
        if data["event"] not in ("message-start", "message-finish"):
            continue
        fields = await checked_usage_fields(policy, data)
        assert "provider-private" not in str(fields)
        collector.observe_message(fields, subagent_run_id=None, public_message_id="public")
    assert collector.terminal_usage() == [
        TokenUsage(
            provider="openai",
            model="gpt-test",
            input_tokens=12,
            output_tokens=4,
            total_tokens=16,
            cached_input_tokens=3,
            cache_write_input_tokens=1,
            reasoning_tokens=2,
        )
    ]


@pytest.mark.parametrize("cost", [None, 0, 0.123])
async def test_billing_reads_same_snapshot_and_preserves_unreported_cost(
    cost: float | None,
) -> None:
    usage: dict[str, Any] = {
        "prompt_tokens": 21,
        "completion_tokens": 6,
        "prompt_tokens_details": {"cached_tokens": 4, "private": "unsafe"},
        "completion_tokens_details": {"reasoning_tokens": 1},
    }
    if cost is not None:
        usage["cost_usd"] = cost
    source = {"usage": usage}
    fields = await checked_usage_fields(
        GatePolicy(tenant_id=uuid4(), mode="enforce"),
        {
            "usage": {"input_tokens": 0, "output_tokens": 0, "estimated_cost": 19},
            "metadata": source,
        },
    )
    assert usage_candidate_from_mapping(fields) == usage_candidate_from_mapping(source)
    assert ("estimated_cost" in fields["usage_metadata"]) == (cost is not None)
    assert "unsafe" not in str(fields)


async def test_sensitive_labels_malformed_counts_and_nonfinite_cost_remain_private() -> None:
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce")
    fields = await checked_usage_fields(
        policy,
        {
            "metadata": {"provider": "user@example.com", "model": "not a model label"},
            "usage": {"input_tokens": "bad", "output_tokens": True},
        },
    )
    assert fields == {}
    for malformed in (float("inf"), "not a number", True, 10**400):
        fields = await checked_usage_fields(
            policy,
            {"usage": {"input_tokens": 0, "output_tokens": 0, "estimated_cost": malformed}},
        )
        assert fields == {
            "usage_metadata": {"input_tokens": 0, "output_tokens": 0, "total_tokens": 0}
        }


async def test_unavailable_mandatory_detector_does_not_release_provider_labels() -> None:
    policy = GatePolicy(tenant_id=uuid4(), mode="enforce", required_detector="kr_model")
    with pytest.raises(GateRejected) as rejected:
        await checked_usage_fields(policy, {"response_metadata": {"model_name": "gpt-test"}})
    assert rejected.value.reason == GateReason.DETECTOR_UNAVAILABLE


async def test_run_secret_and_internal_offload_marker_never_become_model_labels() -> None:
    token = set_run_secrets(["privateKey42"])
    try:
        fields = await checked_usage_fields(
            GatePolicy(tenant_id=uuid4(), mode="observe"),
            {
                "metadata": {"model": "model-privateKey42", "provider": "model/.moldy-offload/id"},
                "usage": {"input_tokens": 1, "output_tokens": 2},
            },
        )
    finally:
        reset_run_secrets(token)
    assert fields == {"usage_metadata": {"input_tokens": 1, "output_tokens": 2, "total_tokens": 3}}


@pytest.mark.parametrize("cost", [584775, 0, True, -1, 999999999950, "584775"])
async def test_checked_gateway_cost_survives_checkpoint_and_zero_catalog_rates(cost):
    from app.agent_runtime.message_utils import extract_usage_breakdown

    fields = await checked_usage_fields(
        GatePolicy(tenant_id=uuid4(), mode="enforce"),
        {"usage_metadata": {"input_tokens": 7695, "output_tokens": 17, "moldy_cost_usd_e8": cost}},
    )
    usage = fields["usage_metadata"]
    if type(cost) is not int or not 0 <= cost < 999999999950:
        assert "moldy_cost_usd_e8" not in usage
        return
    msg = AIMessageChunk(content="", usage_metadata=usage)
    result = extract_usage_breakdown(msg, cost_per_input_token=0, cost_per_output_token=0)
    assert result and result.estimated_cost == cost / 100_000_000
