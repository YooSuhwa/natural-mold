from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.async_tasks import results
from app.config import settings
from app.hooks.base import ModelCharge
from app.models.conversation_run import ConversationRun
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import Reservation
from app.models.independent_chat_job import IndependentChatJob
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.services.conversation_run_state import transition_run
from app.services.conversation_run_transitions import _transition
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_moldy_delegations import ROUTE, followup, review
from tests.test_moldy_linked_self import connect
from tests.test_moldy_self_task import WORK
from tests.test_moldy_self_task import main_run as main_run
from tests.test_moldy_sessions import configured as configured
from tests.test_spend_recovery import writer

CTX = unit_context(TEST_USER_ID)


async def delegate(client, body, target):
    card = (await client.post(ROUTE, json=review(body, target))).json()
    assert card["action"] == "delegate"
    req = {
        **body,
        "request_id": str(uuid4()),
        "typed_args": {
            **body["typed_args"],
            "delegation": {"target_id": str(target), "confirmation_id": card["confirmation_id"]},
        },
    }
    res = await client.post(WORK, json=req)
    assert res.status_code == 201, res.text
    return res.json()


async def stop(client, main, view):
    path = f"{WORK}/{view['work_id']}/actions"
    cancel = {
        "action_id": str(uuid4()),
        "action": "cancel",
        "expected_revision": view["revision"],
        "step_id": view["steps"][0]["step_id"],
        "main": main,
    }
    first = await client.post(path, json=cancel)
    assert first.status_code == 200, first.text
    again = await client.post(path, json=cancel)
    assert again.status_code == 200 and again.json() == first.json()


def measured(amount):
    metrics = RunMetricsAccumulator(started_at=None)
    charge = ModelCharge(uuid4(), 30, 14, amount)
    metrics.record_charge(charge)
    metrics.record_charge(charge)
    metrics.record_private_model_usage(
        "priced", {"usage_metadata": {"input_tokens": 30, "output_tokens": 14}}
    )
    return metrics


async def finish(run, metrics, status):
    async def provider_finished():
        return await _transition(
            run.id,
            "completed",
            run_metrics=metrics,
            model_name="local-price",
            tenant=CTX,
            cancellation_ack_worker_id=run.worker_instance_id,
            allow_workerless_cancellation_ack=run.worker_instance_id is None,
        )

    _, actual = await provider_finished()
    assert actual == status
    with pytest.raises(ValueError, match="Invalid run status transition"):
        await provider_finished()
    await writer().recover()
    await writer().recover()


@pytest.mark.parametrize("mode", ["self", "delegated"])
@pytest.mark.parametrize("inbox", [True, False])
async def test_managed_task_deadline_stops_actual_work(
    db, client, main_run, configured, monkeypatch, mode, inbox
):
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", inbox)
    monkeypatch.setattr(results, "_scan_after", None)
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    if mode == "self":
        view = (await client.post(WORK, json=main_run)).json()
    else:
        target = await connect(db, client, main_run, configured)
        view = await delegate(client, await followup(db, main_run), target.id)
    job = (await db.scalars(select(IndependentChatJob))).one()
    run = await db.get_one(ConversationRun, job.child_run_id)
    assert run.execution_contract_version is None
    await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-deadline")
    run.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=29)
    await db.commit()
    await results.recover_task_results()
    await db.refresh(run)
    assert run.status == "running" and not run.cancel_requested_at
    run.started_at -= timedelta(minutes=2)
    await db.commit()
    for _ in range(2):
        await results.recover_task_results()
    await db.refresh(run)
    await db.refresh(job)
    assert job.timed_out_at and run.status == "canceling" and run.cancel_requested_at
    await db.commit()
    await finish(run, measured(0.25), "canceled")
    await results.recover_task_results()
    await db.refresh(run)
    assert run.status == "canceled" and run.cancellation_acknowledged_at
    response = (await client.get(WORK + "/" + view["work_id"])).json()
    assert response["state"] == "canceled" and response["reason_code"] == "timeout"
    assert not response["allowed_actions"]
    assert not await db.scalar(select(Reservation))
    cost = (await db.scalars(select(DailySpendUser))).one()
    assert (cost.request_count, cost.total_cost_usd) == (1, Decimal("0.25"))
    assert launch.await_count == 1


@pytest.mark.parametrize("partial", [False, True])
async def test_two_delegations_late_completion_never_rebills(
    db, client, main_run, configured, monkeypatch, partial
):
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    target = await connect(db, client, main_run, configured)
    first = await delegate(client, await followup(db, main_run), target.id)
    from tests.test_moldy_proposals import begin
    from tests.test_moldy_proposals import finish as complete

    turn, _ = await begin(db, main_run, "후속 범위를 별도로 조사해 주세요.")
    await complete(db, turn)
    second = await delegate(
        client,
        {**main_run, "typed_args": {"format": "text", "instruction_ref": str(turn.id)}},
        target.id,
    )
    children = []

    for view in (first, second):
        job = await db.get_one(IndependentChatJob, UUID(view["steps"][0]["independent_job_id"]))
        run = await db.get_one(ConversationRun, job.child_run_id)
        await transition_run(
            db, run, "running", worker_instance_id="moldy-eg-e-" + str(len(children))
        )
        children.append(run)
        await db.commit()
    a, b = children
    assert a.id != b.id and not await db.scalar(select(Reservation))
    taken = measured(0.25) if partial else RunMetricsAccumulator(started_at=None)
    await stop(client, main_run["main"], first)
    await db.refresh(a)
    await db.refresh(b)
    assert a.status == "canceling" and a.cancel_requested_at
    assert b.status == "running" and not b.cancel_requested_at
    await db.commit()
    await finish(a, taken, "canceled")
    await finish(b, measured(0.75), "completed")
    assert (await client.get(WORK + "/" + first["work_id"])).json()["state"] == "canceled"
    assert (await client.get(WORK + "/" + second["work_id"])).json()["state"] == "completed"
    assert not await db.scalar(select(Reservation))
    expected = {b.id: 44}
    if partial:
        expected[a.id] = 44
    usage = (await db.scalars(select(TokenUsage))).all()
    assert len(usage) == len(expected)
    assert {r.run_id: r.total_tokens for r in usage} == expected
    events = (await db.scalars(select(SpendEvent))).all()
    assert len(events) == len(expected) and all(e.settled_at for e in events)
    assert {e.cost_usd for e in events} == (
        {Decimal("0.25"), Decimal("0.75")} if partial else {Decimal("0.75")}
    )
    cost = (await db.scalars(select(DailySpendUser))).one()
    assert (
        cost.request_count,
        cost.total_tokens_in,
        cost.total_tokens_out,
        cost.total_cost_usd,
    ) == ((2, 60, 28, Decimal(1)) if partial else (1, 30, 14, Decimal("0.75")))
    assert launch.await_count == 2


@pytest.mark.parametrize("waiting", [True, False])
async def test_canceled_before_start_does_not_charge_or_restart(
    db, client, main_run, monkeypatch, waiting
):
    from app.models.organization import Tenant
    from app.services.moldy_turns import dispatch, next_turns

    if waiting:
        tenant = await db.get_one(Tenant, CTX.tenant_id)
        tenant.limits = {"concurrent_run_limit": 2}
        await db.commit()
    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    res = await client.post(WORK, json=main_run)
    assert res.status_code == (202 if waiting else 201), res.text
    view = res.json()
    if waiting:
        assert await next_turns(db) == [(CTX, UUID(view["work_id"]))]
    await stop(client, main_run["main"], view)
    if waiting:
        assert not await dispatch(db, CTX, UUID(view["work_id"]))
        assert not await db.scalar(select(IndependentChatJob))
        assert await next_turns(db) == []
    else:
        job = (await db.scalars(select(IndependentChatJob))).one()
        run = await db.get_one(ConversationRun, job.child_run_id)
        assert run.started_at is None and run.worker_instance_id is None
        await db.commit()
        await finish(run, RunMetricsAccumulator(started_at=None), "canceled")
    replay = await client.post(WORK, json=main_run)
    assert replay.status_code == 200 and replay.json()["state"] == "canceled"
    assert launch.await_count == int(not waiting)
    for table in (Reservation, TokenUsage, SpendEvent, DailySpendUser):
        assert not await db.scalar(select(table))


@pytest.mark.parametrize("block", ["quota_exceeded", "policy"])
@pytest.mark.parametrize("mode", ["self", "delegated"])
async def test_claimed_task_cannot_spend_after_monthly_limit_changes(
    db, client, main_run, configured, monkeypatch, mode, block
):
    from app.agent_runtime import prepared_run_inputs
    from app.models.organization import Organization, Tenant
    from app.services.conversation_run_queue_launch import launch_claimed_input_here
    from tests.authz import prepared_adapter_testkit as keys
    from tests.authz import prepared_materialization_testkit as kit
    from tests.authz import prepared_queue_testkit as queue

    launch = AsyncMock()
    monkeypatch.setattr("app.routers.moldy.launch_claimed_input", launch)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    if mode == "self":
        view = (await client.post(WORK, json=main_run)).json()
    else:
        target = await connect(db, client, main_run, configured)
        view = await delegate(client, await followup(db, main_run), target.id)
    job = (await db.scalars(select(IndependentChatJob))).one()
    tenant = await db.get_one(Tenant, CTX.tenant_id)
    org = await db.get_one(Organization, CTX.org_id)
    if block == "policy":
        tenant.limits = {"monthly_spend_limit": "0"}
        tenant.updated_at += timedelta(seconds=1)
    else:
        org.monthly_spend_limit = Decimal(0)
    await db.commit()
    kit.fresh_registry(monkeypatch)
    keys.patch_keys(monkeypatch)
    monkeypatch.setattr(
        prepared_run_inputs,
        "materializer_seams",
        lambda: kit.seams(kit.ScriptedFactory({}), kit.FakeMcpServer()),
    )
    assert launch.await_args is not None
    input_id = launch.await_args.args[0]
    await launch_claimed_input_here(input_id, expected_run_id=job.child_run_id)
    child = await queue.await_run(job.child_run_id)
    assert child.status == "failed"
    assert child.error_code == (
        "quota_exceeded" if block == "quota_exceeded" else "CONVERSATION_NOT_FOUND"
    )
    org.monthly_spend_limit = None
    if block == "policy":
        tenant.limits = {}
    await db.commit()
    relaunch = AsyncMock()
    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.start_conversation_run", relaunch
    )
    await launch_claimed_input_here(input_id, expected_run_id=job.child_run_id)
    relaunch.assert_not_awaited()
    assert (await queue.await_run(job.child_run_id)).status == "failed"
    assert not kit.SENDS
    for table in (Reservation, TokenUsage, SpendEvent, DailySpendUser):
        assert not await db.scalar(select(table))
    response = (await client.get(WORK + "/" + view["work_id"])).json()
    assert response["state"] == "failed"
    assert response["reason_code"] == (
        "quota_exceeded" if block == "quota_exceeded" else "unavailable"
    )
    assert not response["allowed_actions"]
