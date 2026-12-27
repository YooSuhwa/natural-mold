import asyncio
from dataclasses import replace
from decimal import Decimal
from uuid import uuid4, uuid5

import pytest
from sqlalchemy import select

from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationSet as EvaluationSet
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.models.spend_event import SpendEvent
from app.services import spend_events
from app.services.execution_contract import settlement
from app.services.execution_contract.identity import digest
from app.services.execution_contract.settlement import Evidence, reconcile
from app.services.spend_flush import write_daily_spend
from app.skills.intake.agent_ledger import history_usage, usage_for_run
from app.skills.intake.agent_lifecycle import AgentJob
from app.skills.intake.agent_recovery import recover_agents
from tests.authz.test_f13_skill_evaluation import _enforce
from tests.conftest import TestSession, make_user
from tests.execution_contract.test_agent_budget import FIRST, GRADE, SECOND
from tests.execution_contract.test_agent_budget import scenario as scenario
from tests.execution_contract.test_agent_receipts import charge, hold_for, spend
from tests.execution_contract.test_evaluation import job as job

pytest_plugins = ["tests.authz.test_f13_skill_evaluation"]


@pytest.fixture
async def pending(db, scenario, monkeypatch):
    context = scenario.context
    run = await db.get_one(Run, context.run_id)
    actor, skill = f"user:{run.user_id}", f"skill:{run.skill_id}"
    _enforce(
        monkeypatch,
        (actor, "can_use", skill),
        (actor, "can_edit", skill),
        (actor, "can_view", skill),
    )
    run.runner_model = "synthetic"
    run.runner_version = "moldy-agent-1"
    run.grader_prompt_version = "independent-5"
    run.eval_schema_version = 2
    plan = {
        **scenario.plan,
        "model": run.runner_model,
        "runner_version": run.runner_version,
        "prompt": run.grader_prompt_version,
        "max_trials": 1,
    }
    del plan["quote_id"]
    plan["quote_id"] = digest(plan)
    run.run_config = {**context.config, "quote": plan}
    await db.commit()
    context.config["quote"] = plan
    await scenario.reserve(db)
    first = await scenario.claim(db)
    await db.commit()
    line = charge(scenario, first.attempt_id)
    await reconcile(db, first.attempt_id, Evidence("charged", FIRST), (line,))
    await db.commit()
    second = await scenario.claim(db, SECOND)
    await db.commit()
    return second.attempt_id


async def _finish(db, scenario, status, *, measured=False):
    ctx = scenario.context
    job = AgentJob(
        ctx,
        ctx.organization,
        scenario.start.replace(tzinfo=None),
        asyncio.get_running_loop().time() + 3600,
    )
    if status == "completed":
        trial = (await db.scalars(select(Trial).where(Trial.run_id == ctx.run_id))).one()
        events = await usage_for_run(db, job.owner, job.id)
        if measured:
            next(event for event in events if event["slot"] == SECOND).update(
                tokens_in=25, tokens_out=2
            )
        await job.save_trial(
            db,
            trial.id,
            {
                "status": "unmeasured",
                "passed": None,
                "reason_code": "provider_unknown",
                "model_calls": len(events),
                "tokens_in": 35 if measured else None,
                "tokens_out": 4 if measured else None,
            },
        )
        await job.complete(db, events)
    elif status == "cancelled":
        await job.interrupt(db, [], "cancelled")
    else:
        assert await recover_agents(TestSession) == 1
    assert await recover_agents(TestSession) == 0
    return f"/api/skills/{ctx.skill_id}/evaluations/{ctx.evaluation_set_id}"


async def _read(client, path):
    response = await client.get(path)
    assert response.status_code == 200, response.text
    return response.json()


@pytest.mark.parametrize("status", ["completed", "failed", "cancelled"])
async def test_reopening_terminal_evaluations_shows_the_late_receipt(
    db, scenario, pending, raw_client, status
):
    path = await _finish(db, scenario, status)
    history = f"{path}/runs?kind=agent"
    (before,) = await _read(raw_client, history)
    assert before["status"] == status
    assert before["usage"]["measurement_state"] == "partial"
    assert before["usage"]["known_tokens_in"] == 10
    assert before["usage"]["known_cost_usd"] == 0.00006
    assert before["usage"]["cost_usd"] is None
    late = charge(scenario, pending, incoming=25)
    for receipt in (late, late, charge(scenario, pending, incoming=50)):
        result = await reconcile(db, pending, Evidence("charged", SECOND), (receipt,))
        await db.commit()
        assert result.actual == Decimal("0.00010500")
    assert result.effect_state == "conflict"
    assert await recover_agents(TestSession) == 0
    (after,) = await _read(raw_client, history)
    assert after["usage"]["measurement_state"] == "complete"
    assert after["usage"]["exact_cost_usd"] == "0.00016500"
    assert after["usage"]["cost_usd"] == after["usage"]["known_cost_usd"] == 0.000165
    assert after["usage"]["model_calls"] == 2
    assert after["usage"]["tokens_in"] == 35 and after["usage"]["tokens_out"] == 4
    assert {**before, "usage": after["usage"]} == after
    assert (await _read(raw_client, path))["latest_agent_run"] == after
    sets = await _read(raw_client, path.rsplit("/", 1)[0])
    assert sets[0]["latest_agent_run"] == after
    trials = f"{path}/runs/{after['id']}/trials"
    (summary,) = await _read(raw_client, trials)
    detail = await _read(raw_client, f"{trials}/{summary['id']}")
    for row in (summary, detail):
        assert row["model_calls"] == 2
        assert row["tokens_in"] == 35 and row["tokens_out"] == 4
        assert row["cost_usd"] == "0.00016500"
        assert row["status"] == "unmeasured" and row["passed"] is None
    assert (await spend(db)).total_cost_usd == Decimal("0.00016500")


async def test_partial_history_only_counts_confirmed_work_and_grading(
    db, scenario, pending, raw_client
):
    grade = await scenario.claim(db, GRADE)
    await db.commit()
    path = await _finish(db, scenario, "failed")
    late = charge(scenario, pending, incoming=25)
    await reconcile(db, pending, Evidence("charged", SECOND), (late,))
    source = digest(["https://gateway.invalid/v1", "late-grade"])
    proof = Evidence("charged", source)
    wrong = charge(scenario, uuid4(), source=source)
    rejected = await reconcile(db, grade.attempt_id, proof, (wrong,))
    assert rejected.effect_state == "conflict"
    await db.commit()
    (partial,) = await _read(raw_client, f"{path}/runs?kind=agent")
    usage = partial["usage"]
    assert usage["model_calls"] == 3 and usage["measurement_state"] == "partial"
    assert usage["known_tokens_in"] == 35 and usage["known_tokens_out"] == 4
    assert usage["known_cost_usd"] == 0.000165
    assert usage["cost_usd"] is None and usage["tokens_in"] is None
    trials = f"{path}/runs/{partial['id']}/trials"
    (trial,) = await _read(raw_client, trials)
    assert trial["cost_usd"] is None and trial["tokens_in"] is None
    free = charge(scenario, grade.attempt_id, source=source, total="0")
    await reconcile(db, grade.attempt_id, proof, (free,))
    await db.commit()
    (final,) = await _read(raw_client, f"{path}/runs?kind=agent")
    assert final["usage"]["exact_cost_usd"] == "0.00016500"
    assert final["usage"]["tokens_in"] == 45 and final["usage"]["tokens_out"] == 6
    (trial,) = await _read(raw_client, trials)
    assert trial["cost_usd"] == "0.00016500" and trial["model_calls"] == 3


async def test_expired_archived_run_only_shows_verified_usage_in_original_scope(
    db, scenario, pending, raw_client, private_scopes, monkeypatch
):
    from app.skills.intake.maintenance import erase_run_payload

    path = await _finish(db, scenario, "cancelled")
    ctx = scenario.context
    saved = await db.get_one(EvaluationSet, ctx.evaluation_set_id)
    saved.generation_strategy = {"hidden": True}
    run = await db.get_one(Run, ctx.run_id, populate_existing=True)
    await erase_run_payload(db, ctx.organization, run)
    await db.commit()
    await reconcile(db, pending, Evidence("unsent", "audit", uuid4(), "confirmed_no_send"))
    await db.commit()
    root = path.rsplit("/", 1)[0]
    (archived,) = await _read(raw_client, f"{root}?archived=true")
    latest = archived["latest_agent_run"]
    assert latest["usage"]["model_calls"] == 1
    assert latest["usage"]["exact_cost_usd"] == "0.00006000"
    assert latest["usage"]["tokens_in"] == 10
    trials = f"{path}/runs/{ctx.run_id}/trials"
    (summary,) = await _read(raw_client, trials)
    detail = f"{trials}/{summary['id']}"
    expired = await _read(raw_client, detail)
    assert expired["record_status"] == "expired"
    assert expired["record"] is expired["files"] is expired["grade"] is None
    assert expired["model_calls"] == 1 and expired["cost_usd"] == "0.00006000"
    actor, skill = f"user:{ctx.organization.user_id}", f"skill:{ctx.skill_id}"
    _enforce(monkeypatch, (actor, "can_use", skill), (actor, "can_view", skill))
    assert (await _read(raw_client, trials))[0]["model_calls"] == 1
    assert (await raw_client.get(detail)).status_code == 403
    raw_client.cookies.set(ACTIVE_ORG_COOKIE, str(private_scopes.second.org_id))
    for url in (path, f"{path}/runs?kind=agent", trials, detail):
        assert (await raw_client.get(url)).status_code == 404


async def test_measured_tokens_survive_while_a_price_is_unknown(db, scenario, pending, raw_client):
    path = await _finish(db, scenario, "completed", measured=True)
    (run,) = await _read(raw_client, f"{path}/runs?kind=agent")
    assert run["usage"]["tokens_measured"] is True
    assert run["usage"]["tokens_in"] == 35 and run["usage"]["tokens_out"] == 4
    assert run["usage"]["cost_usd"] is None and run["usage"]["known_cost_usd"] == 0.00006
    (trial,) = await _read(raw_client, f"{path}/runs/{run['id']}/trials")
    assert trial["tokens_in"] == 35 and trial["tokens_out"] == 4 and trial["cost_usd"] is None
    late = charge(scenario, pending, incoming=30)
    await reconcile(db, pending, Evidence("charged", SECOND), (late,))
    await db.commit()
    (final,) = await _read(raw_client, f"{path}/runs?kind=agent")
    assert final["usage"]["tokens_in"] == 40 and final["usage"]["exact_cost_usd"] == "0.00018000"


async def test_receipts_need_the_original_owner_scope_even_without_rls(
    db, scenario, pending, raw_client
):
    path = await _finish(db, scenario, "failed")
    ctx = scenario.context.organization
    late = charge(scenario, pending, incoming=25)
    await reconcile(db, pending, Evidence("charged", SECOND), (late,))
    await db.commit()
    run = await db.get_one(Run, scenario.context.run_id, populate_existing=True)
    for key in ("user_id", "org_id", "tenant_id"):
        foreign = replace(ctx, **{key: uuid4()})
        assert await history_usage(db, foreign, [run]) == {}
    receipt = await db.get_one(SpendEvent, (ctx.tenant_id, uuid5(pending, "model")))
    receipt.user_id = (await make_user(db)).id
    await db.commit()
    (exposed,) = await _read(raw_client, f"{path}/runs?kind=agent")
    assert exposed["usage"]["measurement_state"] == "partial"
    assert exposed["usage"]["known_tokens_in"] == 10
    assert exposed["usage"]["known_cost_usd"] == 0.00006


async def test_confirmed_and_settled_receipts_give_the_same_usage_without_a_snapshot(
    db, scenario, pending, raw_client, monkeypatch
):
    path = await _finish(db, scenario, "failed")
    run = await db.get_one(Run, scenario.context.run_id, populate_existing=True)
    run.usage = None
    await db.commit()
    assert (await hold_for(db, scenario, SECOND)).state == "unknown"
    late = charge(scenario, pending, incoming=25)
    with monkeypatch.context() as staged:
        staged.setattr(settlement, "write_daily_spend", spend_events.stage_in_transaction)
        posted = await reconcile(db, pending, Evidence("charged", SECOND), (late,))
        assert posted.accounting_state == "confirmed"
        await db.commit()
    (confirmed,) = await _read(raw_client, f"{path}/runs?kind=agent")
    assert confirmed["usage"]["exact_cost_usd"] == "0.00016500"
    assert confirmed["usage"]["tokens_in"] == 35 and confirmed["usage"]["tokens_out"] == 4
    assert (await spend(db)).total_cost_usd == Decimal("0.00006000")
    entries = await spend_events.pending(scenario.context.organization.tenant_id, TestSession, 10)
    await write_daily_spend(db, entries)
    posted = await reconcile(db, pending, Evidence("charged", SECOND), (late,))
    assert posted.accounting_state == "settled"
    await db.commit()
    (settled,) = await _read(raw_client, f"{path}/runs?kind=agent")
    assert settled["usage"] == confirmed["usage"]
    assert (await spend(db)).total_cost_usd == Decimal("0.00016500")
    run.usage = settled["usage"]
    await db.commit()
    trials = f"{path}/runs/{run.id}/trials"
    (trial,) = await _read(raw_client, trials)
    assert trial["cost_usd"] == "0.00016500"
    detail = await _read(raw_client, f"{trials}/{trial['id']}")
    assert detail["tokens_in"] == 35 and detail["tokens_out"] == 4
