import json
import stat
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest

from app.llm_gateway.contracts import Route
from scripts.compare_routed_answers import (
    Budget,
    Case,
    Observation,
    Regenerations,
    collect,
    report,
)

OBSERVED = Observation(1000, timedelta(days=14))


async def simulate(directory: Path, worse: int) -> None:
    original, light, judge = uuid4(), uuid4(), uuid4()
    sample = [uuid4() for _ in range(400)]
    worse_cases = set(sample[:worse])

    async def prepare(run_id: UUID) -> Case:
        async def answer(model_id: UUID, instruction: str, text: str, limit: int) -> str:
            if model_id == judge:
                payload = json.loads(text)
                assert payload["question"] == "질문"
                assert {payload["A"], payload["B"]} == {"무난한 답변", "다른 답변"}
                assert all(str(model) not in text for model in (original, light, judge))
                if run_id not in worse_cases:
                    return "TIE"
                return "A" if payload["A"] == "무난한 답변" else "B"
            assert text == "질문"
            return "무난한 답변" if model_id == original else "다른 답변"

        return Case("질문", original, light, judge, answer)

    await collect(directory, sample, prepare, OBSERVED)


def rate(directory: Path, agree: int) -> None:
    decisions = {
        row["id"]: row["verdict"]
        for row in json.loads((directory / "machine.json").read_text())["results"]
    }
    file = directory / "review.json"
    rows = json.loads(file.read_text())
    for i, row in enumerate(rows):
        vote = decisions[row["id"]]
        row["verdict"] = vote if i < agree else ("B" if vote == "A" else "A")
    file.write_text(json.dumps(rows))


async def test_blind_review_thresholds_and_regeneration_gate(tmp_path: Path) -> None:
    directory = tmp_path / "batch"
    await simulate(directory, worse=20)
    review = directory / "review.json"
    assert stat.S_IMODE(review.stat().st_mode) == 0o600
    rows = json.loads(review.read_text())
    assert len({row["id"] for row in rows}) == 50
    assert all(
        set(row) == {"question", "A", "B", "id", "verdict"} and row["verdict"] is None
        for row in rows
    )
    machine = (directory / "machine.json").read_text()
    assert "질문" not in machine and "다른 답변" not in machine
    assert {row["light"] for row in json.loads(machine)["results"]} == {"A", "B"}
    with pytest.raises(ValueError, match="50건"):
        report(directory)
    rate(directory, agree=39)
    assert report(directory)["eligible_for_pilot"] is False
    rate(directory, agree=40)
    summary = report(directory)
    assert summary["eligible_for_pilot"] is True and summary["eligible_for_company"] is False
    upper = summary["upper_95"]
    assert isinstance(upper, float) and 0.075 < upper < 0.08
    assert summary["worse_rate"] == 0.05
    assert summary["human_agreement"] == 0.80
    baseline = Regenerations(5, 100)
    assert report(directory, baseline, Regenerations(7, 100))["eligible_for_company"] is True
    assert report(directory, baseline, Regenerations(8, 100))["eligible_for_company"] is False
    rows = json.loads(review.read_text())
    rows[0]["A"] = "바뀐 답변"
    review.write_text(json.dumps(rows))
    with pytest.raises(ValueError, match="50건"):
        report(directory)


async def test_quality_fails_past_five_percent_even_with_perfect_agreement(tmp_path: Path) -> None:
    directory = tmp_path / "batch"
    await simulate(directory, worse=21)
    rate(directory, agree=50)
    assert report(directory)["eligible_for_pilot"] is False


@pytest.mark.parametrize(
    "observation", [Observation(999, timedelta(days=14)), Observation(1000, timedelta(days=13))]
)
async def test_short_observation_or_duplicate_runs_never_call_models(
    tmp_path: Path, observation: Observation
) -> None:
    async def unexpected(run_id: UUID) -> Case:
        raise AssertionError("not enough evidence for a paid call")

    with pytest.raises(ValueError, match="2주"):
        await collect(tmp_path / "early", [uuid4() for _ in range(400)], unexpected, observation)
    with pytest.raises(ValueError, match="400건"):
        await collect(tmp_path / "repeated", [uuid4()] * 400, unexpected, OBSERVED)


def test_cost_limit_missing_prices_and_invalid_denominators_stop_review() -> None:
    budget = Budget(Decimal("1"))
    priced = Route(
        "provider", "tiny", "fake", input_price=Decimal("0.01"), output_price=Decimal("0.02")
    )
    with pytest.raises(ValueError, match="예상 비용"):
        budget.reserve(priced, 1000, 128)
    with pytest.raises(ValueError, match="단가"):
        budget.reserve(Route("provider", "unpriced", "fake"), 4, 10)
    for counts in ((0, 0), (-1, 30), (31, 30)):
        with pytest.raises(ValueError, match="다시 생성"):
            Regenerations(*counts)
