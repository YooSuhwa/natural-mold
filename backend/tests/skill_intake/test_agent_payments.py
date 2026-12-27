import asyncio
import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID, uuid5

import httpx
import pytest
from sqlalchemy import func, select, update

from app.config import settings
from app.exceptions import AppError
from app.execution_digest import digest
from app.models.credential import Credential
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import ChargeLink, Reservation
from app.models.model import Model
from app.models.skill_evaluation import SkillEvaluationRun
from app.models.spend_event import SpendEvent
from app.models.system_llm_setting import SystemLlmSetting
from app.services.execution_contract.evaluation import finish_evaluation
from app.skills.intake import agent_budget, agent_transport, evaluation_send
from app.skills.intake.agent_caller import AgentCaller
from app.skills.intake.agent_grade import grade_goal
from app.skills.intake.evaluation_trials import add_trial
from tests.skill_intake import agent_plan_fixture
from tests.skill_intake.test_agent_caller import (
    GRADE,
    RETRY,
    SECOND,
    SLOT,
    provider_reply,
)
from tests.skill_intake.test_agent_caller import (
    request as ask,
)
from tests.skill_intake.test_agent_grade import GOOD
from tests.skill_intake.test_evaluation_routes import CHOICE, ORIGIN, register

PRICE = Decimal("0.00004500")


class Gateway:
    def __init__(self, enabled):
        self.active = enabled
        self.calls = []

    def enabled(self, caller):
        return caller == "skill_eval_paid" and self.active

    async def send(self, **kw):
        self.calls.append(kw)
        return await kw["payload"].send(api_key="connector-synthetic", timeout_seconds=60)


async def spent(db, ctx):
    total = await db.scalar(
        select(func.sum(DailySpendUser.total_cost_usd)).where(
            DailySpendUser.tenant_id == ctx.tenant_id,
            DailySpendUser.user_id == ctx.user_id,
            DailySpendUser.org_id == ctx.org_id,
        )
    )
    return total or Decimal(0)


async def hold(db, run_id, slot):
    return (
        await db.scalars(
            select(Reservation)
            .where(Reservation.quote_id == uuid5(run_id, slot))
            .execution_options(populate_existing=True)
        )
    ).one()


@pytest.fixture
async def funded(db, client, monkeypatch, tmp_path, request):
    mode = getattr(request, "param", "direct")
    gateway = Gateway(mode == "gateway")
    if mode in {"gateway", "reverted"}:
        monkeypatch.setattr(evaluation_send, "gateway", gateway)
    model = {}
    if mode == "litellm":
        monkeypatch.setattr(settings, "skill_evaluation_litellm_origin", ORIGIN)
        monkeypatch.setattr(
            settings, "skill_agent_evaluation_litellm_call_max_usd", Decimal("0.009")
        )
        model = {
            "provider": "openai_compatible",
            "url": ORIGIN + "/v1",
            "cost_in": "0.0000001",
            "cost_out": "0.0000005",
        }
    monkeypatch.setattr(agent_plan_fixture, "START", datetime.now(UTC))
    ctx, skill, cases = await agent_plan_fixture.scenario(
        db, client, monkeypatch, tmp_path, **model
    )
    if mode != "shared":
        await register(db, name="example-grader", role="text_fallback", supports_tools=False)
    run, context = await agent_plan_fixture.running(
        db,
        ctx,
        skill,
        cases,
        case_indexes=[0],
        baseline_comparison=False,
        **({} if mode == "shared" else CHOICE),
    )
    gateway.active = not gateway.active
    assert run.started_at
    start, run_id = run.started_at, run.id
    materials = await agent_budget.reserve_run(db, context, started_at=start)
    trial = await add_trial(db, ctx, run_id, case_index=0, repeat_index=0, arm="with_skill")
    assert trial
    before = await spent(db, ctx)
    await db.commit()
    space = materials.open_trial(run_id=run_id, trial_id=trial.id, case_index=0, has_skill=True)
    deadline = asyncio.get_running_loop().time() + 600

    def resume():
        return AgentCaller(db, context, workspace=space, started_at=start, deadline=deadline)

    state = SimpleNamespace(
        ctx=ctx,
        plan=context.config["quote"],
        run_id=run_id,
        case=context.evals[0],
        caller=resume(),
        resume=resume,
        before=before,
        requests=[],
        gateway=gateway,
        responses=[provider_reply()],
        mode=mode,
    )

    async def response(req):
        state.requests.append((json.loads(req.content), db.in_transaction()))
        return state.responses.pop(0)

    monkeypatch.setattr(
        agent_transport,
        "outbound_http_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(response)),
    )
    try:
        yield state
    finally:
        space.close()


async def grade(job):
    return await grade_goal(
        job.caller, case=job.case, answer="30", case_index=0, repeat_index=0, arm="with_skill"
    )


async def finalize(db, job):
    run = await db.get_one(SkillEvaluationRun, job.run_id)
    run.status = "completed"
    await db.flush()
    await finish_evaluation(db, job.ctx, job.run_id)
    await db.commit()


@pytest.mark.parametrize("funded", ["shared"], indirect=True)
async def test_same_model_reserves_and_settles_work_and_grading_separately(db, funded):
    job = funded
    work = await hold(db, job.run_id, SLOT)
    review = await hold(db, job.run_id, GRADE)
    retry = await hold(db, job.run_id, RETRY)
    assert work.state == review.state == retry.state == "reserved"
    assert len({work.reservation_id, review.reservation_id, retry.reservation_id}) == 3
    await db.commit()
    job.responses.append(provider_reply(json.dumps(GOOD)))
    assert (await ask(job.caller)).cost_usd == PRICE
    verdict, reason = await grade(job)
    assert reason is None and verdict == {**GOOD, "criteria_rate": 1}
    (task, _), (graded, _) = job.requests
    assert task["model"] == graded["model"] == "example-runner"
    assert job.case["expected"] not in str(task)
    assert job.case["expected"] in str(graded)
    assert not graded.get("tools")
    await finalize(db, job)
    charges = await agent_budget.usage_for_run(db, job.ctx, job.run_id)
    assert {c["slot"]: Decimal(c["cost_usd"]) for c in charges} == {SLOT: PRICE, GRADE: PRICE}
    assert (await hold(db, job.run_id, RETRY)).state == "released"
    assert await spent(db, job.ctx) - job.before == PRICE * 2


@pytest.mark.parametrize("funded", ["direct", "gateway", "reverted"], indirect=True)
async def test_pinned_payment_path_only_records_the_evaluation_charge(db, funded, caplog):
    job = funded
    gateway = job.mode == "gateway"
    assert job.plan["send_path"] == ("llm_gateway" if gateway else "legacy")
    job.responses.extend([provider_reply("bad"), provider_reply(json.dumps(GOOD))])
    assert (await ask(job.caller)).cost_usd == PRICE
    verdict, reason = await grade(job)
    assert verdict and verdict["goal_met"] == 1 and reason is None
    with pytest.raises(AppError):
        await ask(job.resume())
    await finalize(db, job)
    assert [body["model"] for body, _ in job.requests] == [
        "example-runner",
        "example-grader",
        "example-grader",
    ]
    assert not any(transaction for _, transaction in job.requests)
    assert job.case["expected"] not in str(job.requests[0])
    assert job.case["expected"] in str(job.requests[1])
    events = await agent_budget.usage_for_run(db, job.ctx, job.run_id)
    ledger = {event["slot"]: event for event in events}
    assert set(ledger) == {SLOT, GRADE, RETRY}
    for event in job.caller.events:
        assert ledger[event["slot"]].items() <= event.items()
        attempt = UUID(event["attempt_id"])
        event_id = uuid5(attempt, "model")
        assert event["event_id"] == str(event_id)
        charge = (
            await db.scalars(select(ChargeLink).where(ChargeLink.attempt_id == attempt))
        ).one()
        spend = await db.get_one(SpendEvent, (job.ctx.tenant_id, event_id))
        assert charge.amount == spend.cost_usd == PRICE
        assert charge.reservation_id == (await hold(db, job.run_id, event["slot"])).reservation_id
    assert ledger[GRADE]["attempt_id"] != ledger[RETRY]["attempt_id"]
    assert (await hold(db, job.run_id, SECOND)).state == "released"
    assert await spent(db, job.ctx) - job.before == PRICE * 3 == job.caller.metrics()["cost_usd"]
    assert not any(secret in json.dumps(events) + caplog.text for secret in job.caller.secrets)
    if not gateway:
        assert not job.gateway.calls
        return
    for slot, call in zip([SLOT, GRADE, RETRY], job.gateway.calls, strict=True):
        purpose = slot.partition("/")[0]
        pinned = job.plan["slot_routes"][purpose]
        assert call["spec"] == {
            "caller": "skill_eval_paid",
            "tenant_id": job.ctx.tenant_id,
            "org_id": job.ctx.org_id,
            "user_id": job.ctx.user_id,
            "run_id": None,
        }
        assert call["reserved"] == {
            "job_id": job.run_id,
            "slot": slot,
            "quote_id": job.plan["quote_id"],
            "attempt_id": UUID(ledger[slot]["attempt_id"]),
        }
        assert call["limits"] == (1, 1)
        assert "team_reservation_id" not in str(call)
        assert call["route"] == {
            key: pinned[key] for key in ("provider", "model_name", "base_url", "transport")
        }
        assert call["payload"].route == pinned
        for key in job.caller.secrets:
            assert key not in str(call) + str(call["payload"].body) + str(call["payload"].route)


@pytest.mark.parametrize("purpose", ["agent", "grade"])
@pytest.mark.parametrize(
    "field", ["role", "provider", "model", "endpoint", "rate", "connection", "swap"]
)
async def test_role_changes_after_the_commit_stop_the_original_grant(
    db, funded, monkeypatch, purpose, field
):
    job = funded
    slot = SLOT if purpose == "agent" else GRADE
    if purpose == "grade":
        assert (await ask(job.caller)).cost_usd == PRICE
        job.requests.clear()
    send = job.caller._send

    async def changed(actual, grant, prepared):
        assert slot == actual and grant.send and not db.in_transaction()
        pinned = job.plan["slot_routes"][purpose]
        model = update(Model).where(Model.model_name == pinned["model_name"])
        role = update(SystemLlmSetting).where(SystemLlmSetting.id == UUID(pinned["setting_id"]))
        credential = update(Credential).where(Credential.id == UUID(pinned["credential_id"]))
        other = job.plan["slot_routes"]["grade" if purpose == "agent" else "agent"]
        change = {
            "role": role.values(role="image"),
            "provider": model.values(provider="anthropic"),
            "model": role.values(model_name=other["model_name"]),
            "endpoint": model.values(base_url="https://other.example.invalid/v1"),
            "rate": model.values(cost_per_output_token=Decimal("0.000001")),
            "connection": credential.values(
                updated_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(days=1)
            ),
            "swap": role.values(
                model_name=other["model_name"], credential_id=UUID(other["credential_id"])
            ),
        }[field]
        await db.execute(change.execution_options(synchronize_session=False))
        await db.commit()
        return await send(actual, grant, prepared)

    monkeypatch.setattr(job.caller, "_send", changed)
    operation = grade(job) if purpose == "grade" else ask(job.caller)
    with pytest.raises(AppError) as denied:
        await operation
    assert denied.value.code == "evaluation_changed" and not job.requests
    assert (await hold(db, job.run_id, slot)).state == "unknown"
    assert await spent(db, job.ctx) - job.before == (PRICE if purpose == "grade" else 0)


@pytest.mark.parametrize("field", ["command_consent", "paid_consent", "external_consent"])
async def test_command_and_model_each_read_the_latest_consent(db, funded, field):
    job = funded
    await job.caller.authorize()
    row = await db.get_one(SkillEvaluationRun, job.run_id)
    await db.execute(
        update(SkillEvaluationRun)
        .where(SkillEvaluationRun.id == job.run_id)
        .values(run_config={**row.run_config, field: False})
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    with pytest.raises(AppError):
        await job.caller.authorize()
    with pytest.raises(AppError):
        await ask(job.resume())
    assert (await hold(db, job.run_id, SLOT)).state == "reserved"
    assert not job.requests and await spent(db, job.ctx) == job.before


@pytest.mark.parametrize("funded", ["litellm"], indirect=True)
@pytest.mark.parametrize(
    ("amount", "finish", "reason"),
    [
        ("0", "stop", None),
        ("0.00420000", "length", "invalid_tool_call"),
        ("0.00420000", "missing-body", "invalid_tool_call"),
        (None, "stop", "provider_unknown"),
        ("0.10000001", "stop", "provider_over_limit"),
    ],
)
async def test_litellm_posts_actuals_before_body_validation_and_blocks_resends(
    db, funded, amount, finish, reason
):
    job = funded
    response = (
        provider_reply("", finish="stop")
        if finish == "missing-body"
        else provider_reply(finish=finish)
    )
    call_id = "example-call-id"
    response.headers["x-litellm-call-id"] = call_id
    if amount is not None:
        response.headers["x-litellm-response-cost"] = amount
    job.responses = [response]
    reply = await ask(job.caller)
    assert len(job.requests) == 1
    assert reply.reason_code == reason
    assert reply.cost_usd == (None if amount is None else Decimal(amount))
    if amount is not None:
        assert reply.receipt_ref == digest([ORIGIN + "/v1", call_id])
    if reason:
        with pytest.raises(AppError):
            await ask(job.caller, SECOND)
        with pytest.raises(AppError):
            await ask(job.resume())
    if reason == "provider_over_limit":
        with pytest.raises(AppError) as stopped:
            await ask(job.resume(), GRADE)
        assert stopped.value.code == "provider_blocked"
    await finalize(db, job)
    assert len(job.requests) == 1
    [event] = await agent_budget.usage_for_run(db, job.ctx, job.run_id)
    assert call_id not in str(event)
    assert event["cost_usd"] == (format(Decimal(amount), ".8f") if amount is not None else None)
    assert (await hold(db, job.run_id, SLOT)).state == (
        "settled" if amount is not None else "unknown"
    )
    assert (await hold(db, job.run_id, SECOND)).state == "released"
    assert await spent(db, job.ctx) - job.before == Decimal(amount or "0")


async def test_ambiguous_second_step_keeps_only_its_hold(db, funded):
    job = funded
    job.responses.append(provider_reply(usage=False))
    assert (await ask(job.caller)).cost_usd == PRICE
    assert (await ask(job.caller, SECOND)).reason_code == "provider_unknown"
    await finalize(db, job)
    assert (await hold(db, job.run_id, SLOT)).state == "settled"
    assert (await hold(db, job.run_id, SECOND)).state == "unknown"
    assert (await hold(db, job.run_id, GRADE)).state == "released"
    assert await spent(db, job.ctx) - job.before == PRICE


@pytest.mark.parametrize("funded", ["gateway"], indirect=True)
async def test_disconnected_pinned_gateway_never_falls_back_to_direct(db, funded, monkeypatch):
    job = funded
    assert job.plan["send_path"] == "llm_gateway"
    monkeypatch.setattr(evaluation_send, "gateway", None)
    with pytest.raises(AppError):
        await ask(job.caller)
    assert not job.requests and not job.gateway.calls
    assert (await hold(db, job.run_id, SLOT)).state == "reserved"
    assert await spent(db, job.ctx) == job.before


@pytest.mark.parametrize("funded", ["gateway"], indirect=True)
async def test_gateway_lost_response_never_falls_back_to_direct(db, funded, monkeypatch):
    job = funded

    async def interrupted(**kw):
        job.gateway.calls.append(kw)
        raise httpx.ReadError("synthetic")

    monkeypatch.setattr(job.gateway, "send", interrupted)
    reply = await ask(job.caller)
    assert reply.reason_code == "provider_unknown"
    with pytest.raises(AppError):
        await ask(job.resume())
    assert not job.requests
    [call] = job.gateway.calls
    assert call["reserved"]["slot"] == SLOT
    assert (await hold(db, job.run_id, SLOT)).state == "unknown"
    assert await spent(db, job.ctx) == job.before
