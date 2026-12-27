import json
from decimal import Decimal
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.agent_runtime.run_secrets import add_run_secrets
from app.models.execution_contract import Attempt, ChargeLink
from app.models.model import Model
from app.skills.intake import paid
from tests.skill_intake.test_answer_compatibility import SCORE, prepare, reply, submit, use_provider


async def configure(client, db, tmp_path, monkeypatch):
    worker, path, consent = await prepare(client, db, tmp_path, monkeypatch, compare=False)
    model = (await db.scalars(select(Model).filter_by(model_name="local-fixture"))).one()
    model.cost_per_cache_read_token = Decimal("0.00000025")
    await db.commit()
    options = {"version": 2, "repeats": 1, "trigger_enabled": False, "baseline_comparison": False}
    estimate = await client.post(path.removesuffix("/runs") + "/estimate", json=options)
    assert estimate.status_code == 200, estimate.text
    rate = estimate.json()
    consent.update(
        **options,
        quote_id=rate["quote_id"],
        expires_at=rate["expires_at"],
        budget_usd=rate["maximum_usd"],
    )
    return worker, model, path, consent


async def test_cache_price_is_revalidated_before_acceptance_or_an_approved_answer(
    client, db, tmp_path, monkeypatch
):
    worker, model, path, consent = await configure(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    model.cost_per_cache_read_token = Decimal("0.00000010")
    await db.commit()
    assert (await client.post(path, json=consent)).status_code == 409
    use_provider(monkeypatch, lambda *_: pytest.fail("단가 변경 후 동의 없이 호출했습니다."))
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert await db.scalar(select(Attempt)) is None


async def test_answer_and_grading_charge_only_the_supported_cache_mix(
    client, db, tmp_path, monkeypatch
):
    worker, _, path, consent = await configure(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)

    def respond(system, body):
        value = reply(
            "답" if system.startswith("Answer") else json.dumps(SCORE), finish_reason="stop"
        )
        value.usage_metadata["input_token_details"] = {"cache_read": 16}
        return value

    use_provider(monkeypatch, respond)
    result = await worker.run_once(db, run.id)
    assert result and result.status == "completed" and result.usage
    assert result.usage["exact_cost_usd"] == "0.00005600"
    assert list(await db.scalars(select(ChargeLink.amount))) == [Decimal("0.00002800")] * 2
    assert list(await db.scalars(select(Attempt.tokens_cached))) == [16, 16]


@pytest.mark.parametrize(
    "details",
    [{}, {"cache_read": 21}, {"cache_read": False}, {"cache_creation": 1, "cache_read": 0}],
)
async def test_unsupported_cached_answer_is_not_billed_as_an_ordinary_answer(
    client, db, tmp_path, monkeypatch, details
):
    worker, _, path, consent = await configure(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    sample = reply("답", finish_reason="stop")
    sample.usage_metadata["input_token_details"] = details
    use_provider(monkeypatch, lambda *_: sample)
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert await db.scalar(select(ChargeLink)) is None
    assert (await db.scalars(select(Attempt.outcome))).one() == "unknown"


async def test_answer_does_not_send_a_known_connection_value_to_the_grader(
    client, db, tmp_path, monkeypatch
):
    worker, _, path, consent = await configure(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    marker = 'synthetic-connection-"example"'

    async def provider(db, plan):
        add_run_secrets([marker])

        async def invoke(messages):
            if marker in json.loads(messages[1][1]).get("answer", ""):
                pytest.fail("연결 정보가 섞인 답변을 채점기로 전송했습니다.")
            value = reply("답 " + marker, finish_reason="stop")
            value.usage_metadata["input_token_details"] = {"cache_read": 16}
            return value

        return SimpleNamespace(ainvoke=invoke)

    monkeypatch.setattr(paid, "provider", provider)
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert (await db.scalars(select(ChargeLink.amount))).one() == Decimal("0.00002800")
    assert (await db.scalars(select(Attempt.tokens_cached))).one() == 16
