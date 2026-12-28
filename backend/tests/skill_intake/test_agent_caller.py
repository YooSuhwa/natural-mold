import asyncio
import json
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4, uuid5

import httpx
import pytest
from langchain_core.messages import HumanMessage, SystemMessage
from sqlalchemy import select

from app.agent_runtime.skill_builder.eval_cancellation import (
    EvalCancellationCheckpoint,
    EvalCancellationPhase,
    EvalRunCancelled,
)
from app.exceptions import AppError
from app.models.skill_evaluation import SkillEvaluationRun
from app.services.execution_contract.effects import Claim
from app.services.execution_contract.identity import ContractError
from app.services.execution_contract.settlement import Settlement
from app.services.skill_evaluation_access import SkillEvaluationAccessPlanner
from app.services.skill_evaluation_worker_types import SkillEvaluationContext
from app.skills.intake import (
    agent_budget,
    agent_caller,
    agent_plan,
    agent_transport,
    evaluation_send,
)
from app.skills.intake.agent_caller import AgentCaller
from app.skills.intake.agent_grade import grade_goal
from app.skills.intake.agent_materials import prepare_materials
from app.skills.intake.evaluation_routes import LIMITS, resolve_slot_routes
from app.skills.intake.evaluation_trials import add_trial
from tests.skill_intake.test_agent_grade import GOOD
from tests.skill_intake.test_agent_materials import BUNDLE, INPUT, install
from tests.skill_intake.test_evaluation_routes import CHOICE, register

NOW = datetime(2026, 12, 26, tzinfo=UTC)
SLOT = "agent/0/0/with_skill/0"
SECOND = "agent/0/0/with_skill/1"
GRADE = "grade/0/0/with_skill/0"
RETRY = "grade/0/0/with_skill/1"
CASE = {"input": "합계", "expected": "private-answer", "files": [INPUT]}


def provider_reply(text="30", *, finish="stop", usage=True, status=200):
    response: dict = {
        "choices": [{"finish_reason": finish, "message": {"role": "assistant", "content": text}}]
    }
    if usage:
        response["usage"] = {"prompt_tokens": 5, "completion_tokens": 2}
    return httpx.Response(status, json=response)


async def request(caller, slot=SLOT, *, text=CASE["input"]):
    incoming, outgoing = LIMITS["agent"]
    return await caller.request(
        slot,
        messages=[SystemMessage("규칙"), HumanMessage(text)],
        tools=[],
        input_limit=incoming,
        output_limit=outgoing,
    )


@pytest.fixture
async def job(db, client, tmp_path, monkeypatch):
    ctx, skill, cases = await install(db, client, monkeypatch, tmp_path, BUNDLE)
    cases.evals = [CASE]
    await register(db)
    await register(db, name="example-grader", role="text_fallback", supports_tools=False)
    routes = await resolve_slot_routes(db, ctx, **CHOICE)
    config = {
        "v": 2,
        "quote": {
            "kind": "agent",
            "tenant": str(ctx.tenant_id),
            "quote_id": "approval",
            "timeout": 3600,
            "call_timeout": 60,
            "options": dict(CHOICE),
            "slot_routes": routes,
            "send_path": "legacy",
            "slots": [SLOT, SECOND, GRADE, RETRY],
        },
    }
    run = SkillEvaluationRun(
        user_id=ctx.user_id,
        skill_id=skill.id,
        evaluation_set_id=cases.id,
        kind="agent",
        started_at=NOW.replace(tzinfo=None),
        status="running",
        run_config=config,
    )
    db.add(run)
    await db.commit()
    planner = SkillEvaluationAccessPlanner()
    target = await planner.authorize(db, run)
    runtime = await planner.runtime_context(db, run, target)
    materials = await prepare_materials(
        db, ctx, skill, cases, case_indexes=[0], runtime_context=runtime
    )
    trial = await add_trial(db, ctx, run.id, case_index=0, repeat_index=0, arm="with_skill")
    assert trial
    await db.commit()
    workspace = materials.open_trial(run_id=run.id, trial_id=trial.id, case_index=0, has_skill=True)
    context = SkillEvaluationContext(
        run_id=run.id,
        skill_id=skill.id,
        evaluation_set_id=cases.id,
        skill_version=skill.version,
        skill_content_hash=skill.content_hash,
        evals=cases.evals,
        runtime_context=runtime,
        organization=ctx,
        config=config,
    )
    tx = {}
    state = SimpleNamespace(
        current=NOW,
        sent=[],
        settled=[],
        grants={},
        materials=materials,
        reply=provider_reply(),
        authorized=True,
        context=context,
        workspace=workspace,
    )
    monkeypatch.setattr(agent_caller, "now", lambda: state.current)

    async def revalidate(session, received, *, initial):
        assert received is context and not initial
        await session.execute(select(1))
        if not state.authorized:
            raise AppError("evaluation_changed", "평가 조건 변경", 409)
        return state.materials

    async def permit(session, received, slot, *, started_at):
        assert received is context and started_at == NOW.replace(tzinfo=None)
        assert session.in_transaction()
        if slot in state.grants:
            return replace(state.grants[slot], send=False)
        tx[slot] = session.get_transaction()
        grant = Claim(uuid4(), True, None)
        state.grants[slot] = grant
        return grant

    async def verify(session, received, slot, grant, *, started_at):
        assert received is context and grant == state.grants[slot]
        assert session.in_transaction() and session.get_transaction() is not tx[slot]
        assert not tx[slot].is_active

    async def settle(session, attempt, evidence, lines=()):
        state.settled.append((attempt, evidence, lines))
        if lines:
            return Settlement("completed", "settled", lines[0].amount)
        return Settlement("unknown", "unknown", None)

    async def response(req):
        assert not db.in_transaction()
        state.sent.append(json.loads(req.content))
        reply = state.reply.pop(0) if isinstance(state.reply, list) else state.reply
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(agent_plan, "revalidate", revalidate)
    monkeypatch.setattr(agent_budget, "claim_slot", permit)
    monkeypatch.setattr(agent_budget, "verify_grant", verify)
    monkeypatch.setattr(agent_caller, "reconcile", settle)
    monkeypatch.setattr(
        agent_transport,
        "outbound_http_client",
        lambda **_: httpx.AsyncClient(transport=httpx.MockTransport(response)),
    )
    assert run.started_at
    state.caller = AgentCaller(
        db,
        context,
        started_at=run.started_at,
        deadline=asyncio.get_running_loop().time() + 600,
        workspace=workspace,
    )
    try:
        yield state
    finally:
        state.workspace.close()


async def test_role_specific_charges_and_only_malformed_grade_is_retried(job, caplog):
    caller = job.caller
    reply = await request(caller)
    assert reply.message and reply.message.content == "30" and reply.cost_usd == Decimal("0.000045")
    assert "private-answer" not in json.dumps(job.sent)
    job.reply = [provider_reply("no JSON"), provider_reply(json.dumps(GOOD))]
    result, code = await grade_goal(
        caller, case=CASE, answer="30", case_index=0, repeat_index=0, arm="with_skill"
    )
    assert code is None and result and result["goal_met"] == 1
    assert [sent["model"] for sent in job.sent] == [
        "example-runner",
        "example-grader",
        "example-grader",
    ]
    assert all(
        "tools" not in sent and "private-answer" in json.dumps(sent) for sent in job.sent[1:]
    )
    assert [row["slot"] for row in caller.events] == [SLOT, GRADE, RETRY]
    assert caller.metrics() == {
        "model_calls": 3,
        "tokens_in": 15,
        "tokens_out": 6,
        "cost_usd": Decimal("0.000135"),
    }
    for slot, settled in zip((SLOT, GRADE, RETRY), job.settled, strict=True):
        attempt, evidence, lines = settled
        assert attempt == job.grants[slot].attempt_id
        assert evidence.reference == slot and lines[0].event_id == uuid5(attempt, "model")
    assert caller.secrets == {"synthetic-example-runner", "synthetic-example-grader"}
    assert all(key not in json.dumps(caller.events) + caplog.text for key in caller.secrets)


@pytest.mark.parametrize(
    ("response", "reason", "amount"),
    [
        (provider_reply("part", finish="length"), "invalid_tool_call", "0.00004500"),
        (provider_reply(""), "invalid_tool_call", "0.00004500"),
        (provider_reply(status=403), "provider_blocked", "0.00004500"),
        (provider_reply(usage=False), "provider_unknown", None),
        (httpx.ReadError("lost"), "provider_unknown", None),
    ],
)
async def test_charges_precede_body_validation_and_never_trigger_resend(
    job, response, reason, amount
):
    job.reply = response
    reply = await request(job.caller)
    assert reply.reason_code == reason and not reply.message
    [row] = job.caller.events
    assert row["cost_usd"] == amount
    [(attempt, evidence, lines)] = job.settled
    assert attempt == job.grants[SLOT].attempt_id
    assert evidence.outcome == ("charged" if amount else "unknown")
    assert bool(lines) == bool(amount)
    with pytest.raises(AppError):
        await request(job.caller)
    with pytest.raises(AppError):
        await request(job.caller, SECOND)
    assert SECOND not in job.grants and len(job.sent) == 1


@pytest.mark.parametrize(
    "slot",
    [
        "agent/1/0/with_skill/0",
        "agent/0/1/with_skill/0",
        "agent/0/0/without_skill/0",
        "agent/0/0/with_skill/10",
        "grade/0/0/with_skill/2",
        RETRY,
        SECOND,
    ],
)
async def test_only_the_current_trial_and_next_reserved_step_can_claim(job, slot):
    with pytest.raises(AppError) as error:
        await request(job.caller, slot)
    assert error.value.code == "evaluation_changed"
    assert not job.sent and not job.grants


async def test_preparation_before_grant_and_unknown_gateway_cannot_fall_back(job, monkeypatch):
    assert (await request(job.caller, text="x" * 50000)).reason_code == "context_limit"
    assert not job.grants
    monkeypatch.setattr(evaluation_send, "gateway", None)
    job.caller.plan["send_path"] = job.context.config["quote"]["send_path"] = "llm_gateway"
    with pytest.raises(AppError):
        await request(job.caller)
    assert not job.grants and not job.sent


@pytest.mark.parametrize("cause", ["skip", "stale", "limit", "blocked"])
async def test_missing_grant_is_never_dispatched(job, monkeypatch, cause):
    async def claim(*args, **kwargs):
        if cause == "skip":
            return Claim(uuid4(), False, None)
        raise ContractError(
            {"stale": "stale", "limit": "budget_exceeded", "blocked": "provider_stopped"}[cause]
        )

    monkeypatch.setattr(agent_budget, "claim_slot", claim)
    with pytest.raises(AppError) as exc:
        await request(job.caller)
    assert exc.value.code == {"limit": "provider_over_limit", "blocked": "provider_blocked"}.get(
        cause, "evaluation_changed"
    )
    assert not job.sent and not job.settled


@pytest.mark.parametrize(
    "cause", ["authority", "cancel", "expired", "bytes", "input", "permission", "revision"]
)
async def test_fresh_checks_after_grant_commit_before_dispatch(db, job, monkeypatch, cause):
    send = job.caller._send

    async def after_commit(slot, grant, prepared):
        assert not db.in_transaction()
        if cause == "authority":
            job.authorized = False
        elif cause == "cancel":

            async def cancelled(*args, **kwargs):
                raise EvalRunCancelled(EvalCancellationCheckpoint(EvalCancellationPhase.START))

            monkeypatch.setattr(agent_plan, "revalidate", cancelled)
        elif cause == "expired":
            job.current = NOW + timedelta(hours=1)
        elif cause in ("bytes", "input"):
            original = job.workspace
            staged = (
                replace(job.materials, _skill=(("SKILL.md", b"changed"),))
                if cause == "bytes"
                else replace(job.materials, _inputs=((0, ((INPUT, b"updated"),)),))
            )
            original.close()
            job.workspace = job.caller.workspace = staged.open_trial(
                run_id=original.run_id, trial_id=original.trial_id, case_index=0, has_skill=True
            )
        elif cause == "permission":

            async def stale(*args, **kwargs):
                raise ContractError("stale")

            monkeypatch.setattr(agent_budget, "verify_grant", stale)
        elif cause == "revision":
            job.context.config["quote"]["slot_routes"]["agent"]["connection_revision"] = "changed"
        return await send(slot, grant, prepared)

    monkeypatch.setattr(job.caller, "_send", after_commit)
    with pytest.raises(EvalRunCancelled if cause == "cancel" else AppError) as exc:
        await request(job.caller)
    if cause == "expired":
        assert isinstance(exc.value, AppError) and exc.value.code == "run_timeout"
    assert not job.sent and not job.caller.events and not db.in_transaction()
    assert job.settled[0][1].outcome == "unknown"


async def test_workspace_must_match_the_approved_materials(job, db):
    await db.execute(select(1))
    await job.caller.authorize()
    assert not db.in_transaction()
    job.materials = replace(job.materials, _inputs=((0, ((INPUT, b"another file"),)),))
    with pytest.raises(AppError) as exc:
        await job.caller.authorize()
    assert exc.value.code == "evaluation_changed"
    assert not db.in_transaction()
    with pytest.raises(AppError):
        await request(job.caller)
    assert not job.grants


@pytest.mark.parametrize(
    ("seconds", "trial_left", "expected"),
    [
        (960, 600, 60),
        (3599, 600, 1),
        (3600, 600, "run_timeout"),
        (3550, 29.75, 29.75),
        (3550, 0, "trial_timeout"),
    ],
)
async def test_reserved_run_uses_its_own_deadline_and_remaining_call_limit(
    job, monkeypatch, seconds, trial_left, expected
):
    job.current = NOW + timedelta(seconds=seconds)
    clock = SimpleNamespace(time=lambda: 100)
    timer = SimpleNamespace(get_running_loop=lambda: clock, timeout=asyncio.timeout)
    monkeypatch.setattr(agent_caller, "asyncio", timer)
    job.caller._deadline = 100 + trial_left
    if isinstance(expected, str):
        with pytest.raises(AppError) as exc:
            await request(job.caller)
        assert exc.value.code == expected and not job.sent and not job.grants
        return
    observed = []
    original = agent_transport.PreparedCall.send

    async def observe(self, *, api_key, timeout_seconds):
        observed.append(timeout_seconds)
        return await original(self, api_key=api_key, timeout_seconds=timeout_seconds)

    monkeypatch.setattr(agent_transport.PreparedCall, "send", observe)
    assert not (await request(job.caller)).reason_code
    assert observed == [expected]


async def test_cancellation_after_provider_return_preserves_the_settlement(job, monkeypatch):
    entered, allow = asyncio.Event(), asyncio.Event()
    settle = agent_caller.reconcile

    async def blocked(*args, **kwargs):
        entered.set()
        await allow.wait()
        return await settle(*args, **kwargs)

    monkeypatch.setattr(agent_caller, "reconcile", blocked)
    task = asyncio.create_task(request(job.caller))
    try:
        async with asyncio.timeout(30):
            await entered.wait()
        task.cancel()
    finally:
        allow.set()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(AppError):
        await job.caller.authorize()
    assert job.settled[0][1].outcome == "charged"
    assert job.caller.metrics()["cost_usd"] == Decimal("0.000045")


async def test_cancel_during_provider_wait_holds_the_attempt(job, monkeypatch):
    entered = asyncio.Event()

    async def pending(*args, **kwargs):
        entered.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(agent_transport.PreparedCall, "send", pending)
    task = asyncio.create_task(request(job.caller))
    async with asyncio.timeout(30):
        await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    with pytest.raises(AppError):
        await job.caller.authorize()
    assert job.settled[0][1].outcome == "unknown"
    assert job.caller.metrics()["cost_usd"] is None
    with pytest.raises(AppError):
        await request(job.caller)


@pytest.mark.parametrize("conflict", ["reported", "contract"])
async def test_receipt_conflict_remains_for_review(job, monkeypatch, conflict):
    async def disputed(session, attempt, evidence, lines=()):
        if conflict == "contract":
            if lines:
                raise ContractError("conflicting_amount")
            return Settlement("unknown", "unknown", None)
        return Settlement("conflict", "unknown", None)

    monkeypatch.setattr(agent_caller, "reconcile", disputed)
    reply = await request(job.caller)
    assert reply.reason_code == "provider_unknown" and reply.cost_usd is None
    assert job.caller.events[0]["cost_usd"] is None


async def test_reusing_a_grant_after_restart_cannot_dispatch(job, db):
    assert not (await request(job.caller)).reason_code
    restarted = AgentCaller(
        db,
        job.context,
        started_at=NOW.replace(tzinfo=None),
        deadline=asyncio.get_running_loop().time() + 600,
        workspace=job.workspace,
    )
    with pytest.raises(AppError):
        await request(restarted)
    assert len(job.sent) == 1 and not restarted.events
