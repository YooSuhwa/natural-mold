from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4, uuid5

import pytest
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from app.config import settings
from app.execution_digest import digest
from app.skills.intake.agent_charges import charge, measurements, verified_reply
from app.skills.intake.agent_transport import PaidReply, prepare_call

SLOT = "agent/7/0/with_skill/0"
STAMP = datetime(2026, 12, 26, tzinfo=UTC)
ORIGIN = "https://trial.example.invalid"
ROUTE = {
    "purpose": "agent",
    "model_name": "synthetic-runner",
    "provider": "openai",
    "base_url": "https://api.openai.com/v1",
    "transport": "direct",
    "cost_per_input_token": "0.000003",
    "cost_per_output_token": "0.000015",
    "unit_usd": "0.17817600",
    "input_limit": 49152,
    "output_limit": 2048,
}
BASE = PaidReply(
    message=AIMessage("완료"),
    usage_metadata={"input_tokens": 5, "output_tokens": 2},
    cost_usd=Decimal("0.00004500"),
    duration_ms=42,
    finish_reason="stop",
)


def prepared(**override):
    return prepare_call(
        route={**ROUTE, **override},
        messages=[SystemMessage("규칙"), HumanMessage("질문")],
        tools=[],
        input_limit=49152,
        output_limit=2048,
    )


@pytest.mark.parametrize(
    "reason", [None, "invalid_tool_call", "provider_unknown", "provider_blocked"]
)
def test_a_confirmed_direct_charge_survives_an_unusable_body(reason):
    reply = verified_reply(
        replace(BASE, message=None if reason else BASE.message, reason_code=reason), prepared()
    )
    attempt = uuid4()
    event, evidence, lines = charge(SLOT, attempt, reply, STAMP)
    assert reply.reason_code == reason and evidence.outcome == "charged"
    [line] = lines
    assert evidence.reference == SLOT
    assert line.event_id == uuid5(attempt, "model") and line.amount == BASE.cost_usd
    assert line.model and line.model.usage_date == STAMP.date()
    assert event["attempt_id"] == str(attempt)
    assert event["event_id"] == str(line.event_id)
    assert event["cost_usd"] == "0.00004500" and event["duration_ms"] == 42


@pytest.mark.parametrize(
    "override",
    [
        {"usage_metadata": None},
        {"usage_metadata": {"input_tokens": True, "output_tokens": 2}},
        {"usage_metadata": {"input_tokens": 0, "output_tokens": -1}},
        {"usage_metadata": {"input_tokens": 2**31, "output_tokens": 0}},
        {"cost_usd": None},
        {"cost_usd": Decimal("0")},
        {"cost_usd": Decimal("NaN")},
        {"cost_usd": Decimal("0.000045001")},
        {"receipt_ref": "unrelated-receipt"},
    ],
)
def test_bad_or_conflicting_direct_evidence_stays_pending(override):
    reply = verified_reply(replace(BASE, **override), prepared())
    assert reply.message is None and reply.reason_code == "provider_unknown"
    event, evidence, lines = charge(SLOT, uuid4(), reply, STAMP)
    assert event["cost_usd"] is None
    assert evidence.outcome == "unknown" and not lines


@pytest.fixture
def gateway_call(monkeypatch):
    monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
    monkeypatch.setattr(
        settings, "skill_evaluation_litellm_call_max_usd", Decimal(ROUTE["unit_usd"])
    )
    monkeypatch.setattr(settings, "skill_agent_evaluation_litellm_call_max_usd", None)
    return prepared(provider="openai_compatible", base_url=f"{ORIGIN}/v1")


@pytest.mark.parametrize("invalid", [None, "", "raw-id", "a" * 63])
def test_gateway_charges_require_a_receipt_reference(gateway_call, invalid):
    reply = verified_reply(replace(BASE, receipt_ref=invalid), gateway_call)
    assert reply.reason_code == "provider_unknown" and reply.cost_usd is None
    assert reply.receipt_ref is None


@pytest.mark.parametrize("amount", ["0", "0.01000002", "0.18987654"])
def test_gateway_actual_fee_including_zero_and_overage_is_exact(gateway_call, amount):
    url = f"{ORIGIN}/v1"
    reference = digest([url, "synthetic-call-id"])
    fee = Decimal(amount)
    reply = verified_reply(replace(BASE, receipt_ref=reference, cost_usd=fee), gateway_call)
    assert reply.reason_code == (
        "provider_over_limit" if fee > Decimal(ROUTE["unit_usd"]) else None
    )
    event, evidence, lines = charge(SLOT, uuid4(), reply, STAMP)
    [line] = lines
    assert line.amount == fee and line.source == evidence.reference == reference
    assert evidence.outcome == "charged"
    assert reference not in str(event) and "synthetic-call-id" not in str(event)
    assert measurements([event])["cost_usd"] == fee


def test_only_complete_evidence_can_be_totaled():
    direct = prepared()
    paid, _, _ = charge(SLOT, uuid4(), verified_reply(BASE, direct), STAMP)
    free = replace(
        BASE, cost_usd=Decimal(0), usage_metadata={"input_tokens": 0, "output_tokens": 0}
    )
    zero, _, _ = charge(SLOT, uuid4(), verified_reply(free, direct), STAMP)
    partial, _, _ = charge(
        SLOT, uuid4(), verified_reply(replace(BASE, cost_usd=None), direct), STAMP
    )
    missing, _, _ = charge(SLOT, uuid4(), verified_reply(PaidReply(), direct), STAMP)
    assert zero["tokens_in"] == zero["tokens_out"] == 0
    assert missing["tokens_in"] is None and missing["tokens_out"] is None
    assert measurements([paid, zero]) == {
        "model_calls": 2,
        "tokens_in": 5,
        "tokens_out": 2,
        "cost_usd": BASE.cost_usd,
    }
    assert measurements([paid, partial]) == {
        "model_calls": 2,
        "tokens_in": 10,
        "tokens_out": 4,
        "cost_usd": None,
    }
    assert measurements([paid, missing]) == {
        "model_calls": 2,
        "tokens_in": None,
        "tokens_out": None,
        "cost_usd": None,
    }


def test_unrecognized_reply_metadata_is_not_written_to_the_event_or_reason():
    marker = "opaque-reply-diagnostic"
    override: dict = {"reason_code": marker, "duration_ms": marker}
    bad = replace(BASE, **override)
    reply = verified_reply(bad, prepared(), elapsed_ms=34)
    event, evidence, lines = charge(SLOT, uuid4(), reply, STAMP)
    assert evidence.outcome == "charged" and lines[0].amount == BASE.cost_usd
    assert reply.reason_code == "provider_unknown" and not reply.message
    assert marker not in str(event)
    assert event["duration_ms"] == 34
