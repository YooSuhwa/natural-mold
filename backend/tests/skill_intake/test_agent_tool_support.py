from decimal import Decimal

import pytest
from sqlalchemy import select, update

from app.exceptions import AppError
from app.models.execution_contract import Attempt, Effect, Reservation
from app.models.model import Model
from app.models.skill_evaluation import SkillEvaluationRun
from app.services import skill_evaluation_worker_state as state
from app.skills.intake import agent_budget
from tests.skill_intake.agent_admission import quoted_request, submit_agent
from tests.skill_intake.test_agent_admission import ready as ready
from tests.skill_intake.test_agent_admission import worker as worker
from tests.skill_intake.test_agent_evaluation_api import AGENT


async def _tools(db, enabled, *, model_name="example-runner"):
    await db.execute(
        update(Model)
        .where(Model.model_name == model_name)
        .values(supports_function_calling=enabled)
    )
    await db.commit()


async def _assert_no_spending(db):
    assert await db.scalar(select(Reservation.reservation_id)) is None
    assert await db.scalar(select(Effect.effect_id)) is None
    assert await db.scalar(select(Attempt.attempt_id)) is None


@pytest.mark.parametrize("restore", [False, True])
async def test_lost_tool_support_blocks_only_the_selected_agent(client, db, ready, worker, restore):
    _, _, path = ready
    _, approved = await quoted_request(client, path, AGENT)
    await _tools(db, False)
    availability = f"{path.rsplit('/', 1)[0]}/agent-availability"
    status = await client.get(availability)
    assert status.status_code == 200 and status.json()["available"] is False
    assert status.json()["reason_code"] == "agent_tools_unsupported"
    for route, body in (("estimate", AGENT), ("runs", approved)):
        denied = await client.post(f"{path}/{route}", json=body)
        assert denied.status_code == 409, denied.text
        assert denied.json()["error"]["code"] == "agent_tools_unsupported"
    assert await db.scalar(select(SkillEvaluationRun.id)) is None
    assert worker.pop_next(kind="agent") is None
    await _assert_no_spending(db)

    answer, consent = await quoted_request(client, path, {"version": 2})
    assert answer["runner_model"] == "example-runner"
    accepted = await client.post(f"{path}/runs", json=consent)
    assert accepted.status_code == 201, accepted.text
    assert str(worker.pop_next().run_id) == accepted.json()["id"]

    name = "example-runner" if restore else "example-grader"
    await _tools(db, True, model_name=name)
    options = {} if restore else {"runner_model_id": "text_fallback"}
    assert (await client.get(availability, params=options)).json()["available"] is True
    rid, quote, _ = await submit_agent(client, path, options=options)
    assert quote["slot_models"]["agent"]["model_name"] == name
    assert quote["slot_models"]["grade"]["model_name"] == "example-runner"
    assert worker.pop_next(kind="agent").run_id == rid
    await _assert_no_spending(db)


async def _start(client, db, worker, path, case_index):
    rid, quote, _ = await submit_agent(
        client, path, options={"case_indexes": [case_index], "baseline_comparison": False}
    )
    assert worker.pop_next(kind="agent").run_id == rid
    run = await state.load_run(db, rid)
    assert run
    context = await state.build_context(db, run)
    assert await state.claim_queued(db, run)
    assert await state.confirm_agent_start(db, run, context)
    await state.mark_running(db, run)
    started_at = run.started_at
    assert started_at is not None
    await db.commit()
    return context, started_at, quote


async def test_lost_tool_support_blocks_reservations_until_a_supported_run(
    client, db, ready, worker
):
    _, _, path = ready
    context, started_at, _ = await _start(client, db, worker, path, 2)
    await _tools(db, False)
    with pytest.raises(AppError) as blocked:
        await agent_budget.reserve_run(db, context, started_at=started_at)
    assert blocked.value.code == "evaluation_changed"
    await _assert_no_spending(db)

    await _tools(db, True)
    restored, started_at, quote = await _start(client, db, worker, path, 7)
    assert restored.run_id != context.run_id
    await agent_budget.reserve_run(db, restored, started_at=started_at)
    held = list(
        await db.scalars(select(Reservation.max_amount).where(Reservation.state == "reserved"))
    )
    assert len(held) == quote["max_model_calls"]
    assert sum(held) == Decimal(quote["maximum_usd"])
    assert await db.scalar(select(Attempt.attempt_id)) is None
