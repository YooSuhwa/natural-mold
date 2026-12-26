import json
from decimal import Decimal
from uuid import uuid5

import pytest
from sqlalchemy import select

from app.models.execution_contract import Attempt, ChargeLink
from app.skills.intake import evaluation_send
from tests.skill_intake.test_answer_compatibility import prepare, reply, submit, use_provider


class Gateway:
    def __init__(self, db, active):
        self.db = db
        self.active = active
        self.sent = []

    def enabled(self, caller):
        assert caller == "skill_eval_paid"
        return self.active

    async def send(self, *, spec, route, reserved, limits, payload):
        assert not self.db.in_transaction()
        assert spec["caller"] == "skill_eval_paid" and spec["run_id"] is None
        assert all(spec[key] for key in ("tenant_id", "org_id", "user_id"))
        assert route == {
            "provider": "openai",
            "model_name": "local-fixture",
            "base_url": "https://api.openai.com/v1",
            "transport": "direct",
        }
        assert limits == (1, 1)
        assert payload[0][0] == "system" and json.loads(payload[1][1])["task"] == "질문"
        self.sent.append(reserved)
        return reply("답")


async def quote(client, db, tmp_path, monkeypatch):
    return await prepare(
        client, db, tmp_path, monkeypatch, cases=[{"input": "질문"}], compare=False
    )


@pytest.mark.parametrize("issued", ["legacy", "llm_gateway", None])
async def test_path_changes_affect_only_new_quotes(client, db, tmp_path, monkeypatch, issued):
    gateway = Gateway(db, issued == "llm_gateway")
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    with monkeypatch.context() as old:
        if issued is None:
            old.setattr(evaluation_send, "new_path", lambda: None)
        worker, path, consent = await quote(client, db, tmp_path, monkeypatch)
    gateway.active = not gateway.active
    run = await submit(client, db, path, consent)
    original = json.loads(json.dumps(run.run_config["quote"]))
    assert original.get("send_path") == issued
    assert ("send_path" in original) == (issued is not None)
    assert original["quote_id"] == consent["quote_id"]
    legacy = []

    def callback(system, body):
        assert not db.in_transaction()
        legacy.append(body["task"])
        return reply("답")

    use_provider(monkeypatch, callback)
    completed = await worker.run_once(db, run.id)
    assert completed and completed.status == "completed"
    assert completed.run_config and completed.run_config["quote"] == original
    assert completed.summary
    charges = list(await db.scalars(select(ChargeLink)))
    assert len(charges) == 1 and charges[0].amount == Decimal("0.000040")
    assert charges[0].event_id == uuid5(charges[0].attempt_id, "model")
    if issued == "llm_gateway":
        assert not legacy
        assert gateway.sent == [
            {
                "job_id": run.id,
                "slot": "answer/0/0/with_skill",
                "quote_id": original["quote_id"],
                "attempt_id": charges[0].attempt_id,
            }
        ]
    else:
        assert not gateway.sent and legacy == ["질문"]


@pytest.mark.parametrize("bad_path", ["remove", "other", "llm_gateway", None])
async def test_path_damage_fails_before_reservation(client, db, tmp_path, monkeypatch, bad_path):
    gateway = Gateway(db, False)
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    worker, path, consent = await quote(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    plan = dict(run.run_config["quote"])
    assert plan.pop("send_path") == "legacy"
    if bad_path != "remove":
        plan["send_path"] = bad_path
    run.run_config = {**run.run_config, "quote": plan}
    await db.commit()
    use_provider(monkeypatch, lambda *_: pytest.fail("damaged path reached the provider"))
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert not gateway.sent
    assert not await db.scalar(select(Attempt))


async def test_missing_gateway_never_falls_back_after_consent(client, db, tmp_path, monkeypatch):
    gateway = Gateway(db, True)
    monkeypatch.setattr(evaluation_send, "gateway", gateway)
    worker, path, consent = await quote(client, db, tmp_path, monkeypatch)
    run = await submit(client, db, path, consent)
    assert run.run_config["quote"]["send_path"] == "llm_gateway"
    monkeypatch.setattr(evaluation_send, "gateway", None)
    use_provider(monkeypatch, lambda *_: pytest.fail("switched to legacy after consent"))
    failed = await worker.run_once(db, run.id)
    assert failed and failed.status == "failed"
    assert not gateway.sent and not await db.scalar(select(Attempt))
