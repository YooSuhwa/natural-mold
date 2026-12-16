from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.services.skill_evaluation_usage import UNPRICED, LlmUsageCollector, ModelPricing

PRICE = ModelPricing(Decimal("0.01"), Decimal("0.01"))


@pytest.mark.parametrize(
    ("responses", "state", "cost"),
    [
        ([], "not_called", 0),
        ([None, {}], "unknown", None),
        ([{"input_tokens": 12, "output_tokens": 8}, None], "partial", None),
        ([{"input_tokens": 0, "output_tokens": 0}], "complete", 0),
        ([{"input_tokens": 0}], "unknown", None),
        *[
            ([{"input_tokens": bad, "output_tokens": 0}], "unknown", None)
            for bad in (-1, True, 2.5)
        ],
    ],
)
def test_g09_measurement(responses, state, cost):
    usage = LlmUsageCollector()
    for value in responses:
        usage.add_response(SimpleNamespace(usage_metadata=value))
    result = usage.rollup(PRICE)
    assert result["cost_usd"] == cost
    assert result["measurement_state"] == state
    assert result["tokens_measured"] == (state in {"not_called", "complete"})
    if state == "partial":
        assert result["known_cost_usd"] == 0.20
        assert result["measured_calls"] == result["missing_calls"] == 1
    assert usage.rollup(UNPRICED)["cost_usd"] == (None if responses else 0)
