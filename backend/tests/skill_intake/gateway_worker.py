"""Shared assertions for mocked HTTP and opt-in paid worker trials."""

import hashlib
import json
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid5

import pytest
from sqlalchemy import select

from app.authz.platform_scope import PlatformScope
from app.config import settings
from app.credentials.creation import CredentialCreation
from app.hooks.base import ModelCharge
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import Attempt, ChargeLink, Reservation
from app.models.model import Model
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.spend_event import SpendEvent
from app.models.system_llm_setting import SystemLlmSetting
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake import evaluation_gateway
from tests.authz.unit_scope_fixture import create_test_credential
from tests.skill_intake.test_evaluation import _install_for_evaluation
from tests.sqlite_test_engine import TestSession


class LostWorker(BaseException):
    pass


async def register_gateway(db, origin, key):
    credential = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="openai_compatible",
            name="temporary evaluation",
            data={"api_key": key, "base_url": origin + "/v1"},
        ),
        PlatformScope(),
    )
    model = await db.scalar(select(SystemLlmSetting).filter_by(role="text_primary"))
    model.credential_id = credential.id
    model.model_name = "gpt-4o-mini"
    db.add(
        Model(
            provider="openai_compatible",
            model_name=model.model_name,
            display_name="Test",
            cost_per_input_token=Decimal("0.00000015"),
            cost_per_output_token=Decimal("0.00000060"),
        )
    )
    await db.commit()


def verify_headers(monkeypatch, scenario, log):
    parse = evaluation_gateway.read_receipt

    def inspect_response(response):
        result = parse(response)

        def hashed(key):
            return hashlib.sha256(key.encode()).hexdigest()[:20] if key else None

        body = response.json()
        assert result.usage_metadata == {
            "input_tokens": body["usage"]["prompt_tokens"],
            "output_tokens": body["usage"]["completion_tokens"],
        }
        raw = response.headers["x-litellm-response-cost"]
        assert Decimal(raw).quantize(Decimal("1e-8")) == result.charged
        record = {
            "scenario": scenario,
            "request": hashed(body["id"]),
            "call": hashed(response.headers.get("x-litellm-call-id")),
            "hit": response.headers.get("x-litellm-cache-hit"),
            "amount": str(result.charged),
            **result.usage_metadata,
        }
        if log:
            with Path(log).open("a") as f:
                f.write(json.dumps(record) + "\n")
        return result

    monkeypatch.setattr(evaluation_gateway, "read_receipt", inspect_response)


async def check_worker(client, db, tmp_path, monkeypatch, scenario, origin, key, log=None):
    skill = await _install_for_evaluation(db, client, tmp_path, monkeypatch)
    await register_gateway(db, origin, key)
    path = f"/api/skills/{skill.id}/evaluations"
    create = await client.post(
        path,
        json={
            "name": "사용량 검증",
            "evals": [
                {
                    "input": "연습 271218. 하나와 둘을 더한 결과를 숫자 하나로만 답해 줘.",
                    "expected": "3",
                }
            ],
        },
    )
    assert create.status_code == 201
    path += "/" + create.json()["id"]
    opts = {"version": 2, "trigger_enabled": False, "baseline_comparison": False}
    if scenario == "config":
        from app.services import system_credential_resolver as resolver

        async def unavailable(*args, **kwargs):
            raise resolver.SystemModelNotConfiguredError("text_primary")

        with monkeypatch.context() as setting:
            setting.setattr(resolver, "resolve_system_model", unavailable)
            assert (await client.post(path + "/estimate", json=opts)).status_code == 409
        for field, value in [
            ("origin", None),
            ("origin", "https://wrong.invalid"),
            ("call_max_usd", None),
            ("call_max_usd", Decimal("0.00001")),
        ]:
            with monkeypatch.context() as setting:
                setting.setattr(settings, "skill_evaluation_litellm_" + field, value)
                assert (await client.post(path + "/estimate", json=opts)).status_code == 409
    response = await client.post(path + "/estimate", json=opts)
    assert response.status_code == 200, response.text[:170]
    quote = response.json()
    assert Decimal(str(quote["maximum_usd"])) == Decimal("0.00990")
    assert quote["provider"] == f"LiteLLM ({origin}/v1)"
    assert quote["max_model_calls"] == 3
    worker = SkillEvaluationWorker()
    monkeypatch.setattr("app.routers.skill_evaluations.skill_evaluation_worker", worker)
    submission = {
        **opts,
        "budget_usd": quote["maximum_usd"],
        "expires_at": quote["expires_at"],
        "quote_id": quote["quote_id"],
        "external_consent": True,
        "paid_consent": True,
    }
    if scenario == "config":
        for field in ["external_consent", "paid_consent"]:
            assert (
                await client.post(path + "/runs", json={**submission, field: False})
            ).status_code >= 400
        monkeypatch.setattr(settings, "skill_evaluation_litellm_call_max_usd", Decimal("0.00331"))
        assert (await client.post(path + "/runs", json=submission)).status_code == 409
        assert not await db.scalar(select(Reservation))
        return
    queued = await client.post(path + "/runs", json=submission)
    assert queued.status_code == 201, queued.text[:160]
    run_id = queued.json()["id"]
    duplicate = await client.post(path + "/runs", json=submission)
    assert duplicate.json()["id"] == run_id

    async def cancel():
        result = await client.post(path + "/runs/" + run_id + "/cancel", json={})
        assert result.status_code == 200

    if scenario == "queued_cancel":
        await cancel()
    observed = []
    verify_headers(monkeypatch, scenario, log)
    original = evaluation_gateway.Gateway.ainvoke

    async def observe(self, messages):
        receipt = await original(self, messages)
        observed.append(receipt)
        if scenario == "inflight_cancel":
            await cancel()
        if scenario == "lost_worker":
            raise LostWorker()
        return receipt

    monkeypatch.setattr(evaluation_gateway.Gateway, "ainvoke", observe)
    if scenario == "lost_worker":
        with pytest.raises(LostWorker):
            await worker.run_once(db, UUID(run_id))
        await db.rollback()
        assert await worker.reconcile_stale_runs(TestSession) == 1
        assert await worker.reconcile_stale_runs(TestSession) == 0
        run = await db.get(SkillEvaluationRun, UUID(run_id), populate_existing=True)
        prior = [h.state for h in await db.scalars(select(Reservation))]
        print(scenario, "before reconciliation", prior)
        assert sorted(prior) == ["released", "released", "unknown"]
        assert not await db.scalar(select(ChargeLink))
        attempt = (await db.scalars(select(Attempt))).one()
        receipt = observed[0]
        reference = receipt.reference(origin + "/v1")
        info = receipt.usage_metadata
        event = uuid5(attempt.attempt_id, "model")
        line = replace(
            Line.measured(
                ModelCharge(
                    event,
                    info["input_tokens"],
                    info["output_tokens"],
                    float(receipt.charged),
                    None,
                    datetime.now(UTC).date(),
                )
            ),
            source=reference,
        )
        for _ in range(2):
            await reconcile(db, attempt.attempt_id, Evidence("charged", reference), (line,))
            await db.commit()
    else:
        run = await worker.run_once(db, UUID(run_id))
        await db.commit()
    assert run is not None
    if scenario in {"missing", "same_call", "unavailable"}:
        assert run.status == "failed"
        states = sorted(h.state for h in await db.scalars(select(Reservation)))
        assert states == (
            ["released", "released", "unknown"]
            if scenario != "same_call"
            else ["released", "settled", "unknown"]
        )
        expected_count = 0 if scenario != "same_call" else 1
        assert (
            len(list(await db.scalars(select(ChargeLink))))
            == len(list(await db.scalars(select(SpendEvent))))
            == expected_count
        )
        return
    expected = {
        "format_retry": "completed",
        "free": "completed",
        "invalid_answer": "failed",
        "overage": "failed",
        "normal": "completed",
        "queued_cancel": "cancelled",
        "inflight_cancel": "cancelled",
        "lost_worker": "failed",
    }
    assert run.status == expected[scenario], run.error_message
    assert (
        len(observed)
        in {
            "format_retry": (3,),
            "free": (2,),
            "invalid_answer": (1,),
            "overage": (1,),
            "normal": (2, 3),
            "queued_cancel": (0,),
            "inflight_cancel": (1,),
            "lost_worker": (1,),
        }[scenario]
    )
    replay = await client.post(path + "/runs", json=submission)
    assert replay.json()["id"] == run_id
    assert len(list(await db.scalars(select(SkillEvaluationRun)))) == 1
    links = list(await db.scalars(select(ChargeLink)))
    events = list(await db.scalars(select(SpendEvent)))
    holds = list(await db.scalars(select(Reservation).execution_options(populate_existing=True)))
    daily = list(await db.scalars(select(DailySpendUser)))
    assert (
        len(links) == len(observed) == len(events) == len(list(await db.scalars(select(Attempt))))
    )
    assert len(holds) == (0 if scenario == "queued_cancel" else 3)
    assert sum(h.state == "released" for h in holds) == len(holds) - len(observed)
    total = sum((r.charged for r in observed), Decimal(0))
    incoming = sum(r.usage_metadata["input_tokens"] for r in observed)
    outgoing = sum(r.usage_metadata["output_tokens"] for r in observed)
    check_receipts(origin, observed, links, events, holds)
    assert sum(s.total_cost_usd for s in daily) == total
    assert sum(s.total_tokens_in for s in daily) == incoming
    assert sum(s.total_tokens_out for s in daily) == outgoing
    assert sum(s.request_count for s in daily) == len(observed)
    if run.status == "completed":
        assert run.usage and Decimal(str(run.usage["exact_cost_usd"])) == total
        assert run.usage["tokens_in"] == incoming and run.usage["tokens_out"] == outgoing
    print(scenario, "daily", incoming, outgoing, total, "reservations", [h.state for h in holds])

    if scenario == "normal":
        async with TestSession() as reread:
            stored = await reread.get_one(SkillEvaluationRun, UUID(run_id))
            plan = (stored.run_config or {}).get("quote")
            assert isinstance(plan, dict)
            assert plan["quote_id"] == quote["quote_id"] and plan["rates"] == quote["rate_version"]
            assert plan["provider"] == "openai_compatible" and plan["gateway"] == origin + "/v1"
            assert plan["model"] == stored.runner_model == quote["runner_model"]
            assert stored.usage and Decimal(str(stored.usage["exact_cost_usd"])) == total
        count = len(observed)
        next_quote = (await client.post(path + "/estimate", json=opts)).json()
        assert next_quote["maximum_usd"] == quote["maximum_usd"]
        new = await client.post(
            path + "/runs",
            json={
                **submission,
                "expires_at": next_quote["expires_at"],
                "quote_id": next_quote["quote_id"],
            },
        )
        second = new.json()["id"]
        assert second != run_id
        other = await worker.run_once(db, UUID(second))
        await db.commit()
        assert other is not None
        assert other.status == "completed", other.error_message
        repeat = observed[count:]
        assert len(repeat) in (2, 3)
        assert other.usage and Decimal(str(other.usage["exact_cost_usd"])) == sum(
            r.charged for r in repeat
        )
        links = list(await db.scalars(select(ChargeLink)))
        events = list(await db.scalars(select(SpendEvent)))
        assert len(links) == len(events) == len(observed)
        holds = list(await db.scalars(select(Reservation)))
        check_receipts(origin, repeat, links, events, holds)
        assert sum(
            s.total_cost_usd
            for s in await db.scalars(
                select(DailySpendUser).execution_options(populate_existing=True)
            )
        ) == sum(r.charged for r in observed)


def check_receipts(origin, observed, links, events, holds):
    for receipt in observed:
        ref = receipt.reference(origin + "/v1")
        (link,) = [x for x in links if x.evidence_ref == ref + "//"]
        (event,) = [x for x in events if x.event_id == link.event_id]
        (hold,) = [x for x in holds if x.reservation_id == link.reservation_id]
        assert hold.state == "settled" and event.settled_at
        assert event.cost_usd == link.amount == hold.actual_amount == receipt.charged
        assert event.tokens_in == receipt.usage_metadata["input_tokens"]
        assert event.tokens_out == receipt.usage_metadata["output_tokens"]
        print(ref[:12], event.tokens_in, event.tokens_out, event.cost_usd, hold.state)
