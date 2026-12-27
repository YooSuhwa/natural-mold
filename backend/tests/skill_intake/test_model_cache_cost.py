from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import httpx
import pytest

from app.skills.intake.agent_charges import charge, verified_reply
from app.skills.intake.agent_transport import _reply
from tests.skill_intake.test_agent_charges import prepared


def cost_of(details, **rates):
    request = prepared(**rates)
    payload = {
        "choices": [{"finish_reason": "stop", "message": {"role": "assistant", "content": "완료"}}],
        "usage": {"prompt_tokens": 1393, "completion_tokens": 19, "prompt_tokens_details": details},
    }
    raw = _reply(httpx.Response(200, json=payload), request.route, 49152, 2048)
    reply = verified_reply(raw, request)
    return charge("agent/0/0/with_skill/0", uuid4(), reply, datetime.now(UTC))


def test_discounted_prompt_selects_the_catalog_price_only_for_uncached_tokens():
    event, evidence, lines = cost_of(
        {"cached_tokens": 1152}, cost_per_cache_read_token="0.00000010"
    )
    assert evidence.outcome == "charged"
    assert event["tokens_in"] == 1393 and event["tokens_out"] == 19
    assert lines[0].amount == Decimal("0.00112320")


def test_reservation_can_cover_a_prompt_consisting_entirely_of_higher_priced_reads():
    _, evidence, lines = cost_of(
        {"cached_tokens": 1393}, cost_per_cache_read_token="0.00000400", unit_usd="0.22732800"
    )
    assert evidence.outcome == "charged"
    assert lines[0].amount == Decimal("0.00585700")


def test_no_independent_read_price_keeps_the_prior_quote_and_count():
    _, evidence, lines = cost_of({"cached_tokens": 1152})
    assert evidence.outcome == "charged"
    assert lines[0].amount == Decimal("0.00446400")


@pytest.mark.parametrize(
    "details",
    [
        None,
        {},
        False,
        {"cached_tokens": -1},
        {"cached_tokens": True},
        {"cached_tokens": 1.0},
        {"cached_tokens": 1394},
        {"cached_tokens": "0"},
    ],
)
def test_unverifiable_cache_usage_does_not_turn_into_an_ordinary_charge(details):
    event, evidence, lines = cost_of(details, cost_per_cache_read_token="0.00000010")
    assert evidence.outcome == "unknown" and not lines
    assert event["cost_usd"] is None
