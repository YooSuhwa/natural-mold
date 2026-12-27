import asyncio
import json
import os
import sys
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock
from uuid import UUID, uuid5

import pytest
from sqlalchemy import select, text

from app.config import settings
from app.database import tenant_session
from app.hooks.base import ModelCharge
from app.models.daily_spend_user import DailySpendUser
from app.models.execution_contract import (
    Allocation,
    Attempt,
    ChargeLink,
    Effect,
    Participant,
    Reservation,
)
from app.models.skill_evaluation import SkillEvaluationCleanup as Cleanup
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.models.spend_event import SpendEvent
from app.services import skill_evaluation_worker_leader as ownership
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.skills.intake.agent_budget import usage_for_run
from tests.conftest import TestSession
from tests.integration.agent_evaluation_lane import AgentLane
from tests.integration.agent_evaluation_lane import agent_lane as agent_lane


async def start_owner(lane: AgentLane, phase: str) -> asyncio.subprocess.Process:
    pool = lane.sessions.kw["bind"]
    return await asyncio.create_subprocess_exec(
        sys.executable,
        "-m",
        "tests.integration.agent_evaluation_process",
        stdout=asyncio.subprocess.PIPE,
        env={
            "PATH": os.environ["PATH"],
            "MOLDY_DISABLE_ENV_FILE": "true",
            "MOLDY_TEST_RUN_ROOT": os.environ["MOLDY_TEST_RUN_ROOT"],
            "PYTHON_DOTENV_DISABLED": "1",
            "DATABASE_URL": pool.url.render_as_string(hide_password=False),
            "ENCRYPTION_KEYS": os.environ["ENCRYPTION_KEYS"],
            "DB_POOL_SIZE": "4",
            "DB_MAX_OVERFLOW": "0",
            "SKILL_EVALUATION_ENABLED": "true",
            "SKILL_INSPECTOR_IMAGE": settings.skill_inspector_image,
            "TEST_ROOT": str(settings.data_root),
            "MODEL_EVENTS": str(lane.events),
            "PHASE": phase,
        },
    )


async def wait_for_phase(child: asyncio.subprocess.Process, phase: str) -> dict:
    assert child.stdout
    async with asyncio.timeout(120):
        while line := await child.stdout.readline():
            if line.startswith(b"handoff "):
                record = json.loads(line.removeprefix(b"handoff "))
                assert record["phase"] == phase, record
                return record
        pytest.fail(f"Worker exited before the {phase} checkpoint ({await child.wait()})")


async def assert_live_owner(lane: AgentLane, run_id: UUID) -> None:
    leader_key = ownership._SKILL_EVALUATION_WORKER_LOCK_ID
    run_key = ownership._run_key(run_id)
    locks = text("""
        SELECT (l.classid::bigint << 32) | l.objid::bigint AS lock_id,
               l.pid, a.state, a.xact_start
          FROM pg_locks l JOIN pg_stat_activity a ON a.pid = l.pid
         WHERE l.locktype = 'advisory' AND l.granted AND l.objsubid = 1
           AND l.database = (SELECT oid FROM pg_database WHERE datname = current_database())
           AND a.datname = current_database() AND a.usename = current_user
           AND ((l.classid::bigint << 32) | l.objid::bigint) IN (:leader, :run)
    """)
    first = None
    rows = []
    try:
        async with asyncio.timeout(30), lane.sessions() as db:
            while True:
                assert not await ownership.claim_recovery(db, run_id)
                rows = (await db.execute(locks, {"leader": leader_key, "run": run_key})).all()
                by_key = {row.lock_id: row for row in rows}
                assert len(rows) == 2 and by_key.keys() == {leader_key, run_key}, (
                    f"Expected leader {leader_key} and run {run_key}, observed {rows}"
                )
                leader, active = by_key[leader_key], by_key[run_key]
                assert leader.pid != active.pid, rows
                assert active.state == "idle" and active.xact_start is None, active
                owners = (leader.pid, active.pid)
                if first is None:
                    first = owners
                assert owners == first, rows
                if leader.state == "idle":
                    assert leader.xact_start is None, leader
                    return
                assert leader.state in {"active", "idle in transaction"}, leader
                await db.rollback()
    except TimeoutError:
        pytest.fail(f"Leader check did not finish with both lock owners idle: {rows}")


async def pinned_run(run_id: UUID):
    async with TestSession() as db:
        run = await db.get_one(Run, run_id)
        assert run.started_at and run.runner_model and run.skill_content_hash
        return (
            run.started_at,
            run.runner_model,
            run.runner_version,
            run.grader_prompt_version,
            run.skill_version,
            run.skill_content_hash,
            run.run_config,
        )


async def assert_ledger(run_id: UUID, record: dict, *, recovered=False, charged=False) -> None:
    granted = record["phase"] != "before_commit"
    async with TestSession() as db:
        run = await db.get_one(Run, run_id)
        trial = (await db.scalars(select(Trial).filter_by(run_id=run_id))).one()
        actor = (await db.scalars(select(Participant).filter_by(job_id=run_id))).one()
        rows = await db.execute(
            select(Effect, Reservation)
            .join(Reservation, Reservation.effect_id == Effect.effect_id)
            .where(Effect.request_id == actor.request_id)
        )
        slots = {effect.slot_key: reservation for effect, reservation in rows}
        assert run.run_config
        quote = run.run_config["quote"]
        assert isinstance(quote, dict) and isinstance(quote["slots"], list)
        assert set(slots) == set(quote["slots"])
        assert sum(hold.max_amount for hold in slots.values()) == Decimal(str(quote["cost"]))
        allocations = await db.execute(
            select(Reservation, Allocation)
            .join(Allocation, Allocation.reservation_id == Reservation.reservation_id)
            .where(Reservation.effect_id.in_([hold.effect_id for hold in slots.values()]))
        )
        for hold, allocation in allocations:
            retained = allocation.allocated - allocation.released
            if hold.state == "released":
                assert retained == 0
            elif hold.state in {"settled", "confirmed"}:
                assert retained == hold.actual_amount
            else:
                assert retained == hold.max_amount
        assert run.status == ("failed" if recovered else "running")
        assert trial.status == ("unmeasured" if recovered else "running")
        workspace = Path(settings.data_root) / "skill-evaluation-runs" / str(run_id) / str(trial.id)
        if recovered:
            assert not workspace.parent.exists() and not workspace.parent.is_symlink()
            assert not run.cleanup_pending and run.completed_at
            assert trial.reason_code == "evaluation_interrupted" and trial.passed is None
            assert (run.summary or {}).get("reason_code") == "evaluation_interrupted"
            assert not await db.scalar(select(Cleanup).filter_by(run_id=run_id))
        else:
            assert workspace.is_dir()
            tracked = await db.get_one(Cleanup, trial.id)
            assert tracked.resource_type == "workspace" and tracked.run_id == run_id
        active = slots.pop(record["slot"])
        assert slots and all(
            h.state == ("released" if recovered else "reserved") for h in slots.values()
        )
        attempt = (
            await db.scalars(select(Attempt).filter_by(request_id=actor.request_id))
        ).one_or_none()
        if granted:
            assert attempt and attempt.attempt_id == UUID(record["attempt_id"])
            assert attempt.effect_id == active.effect_id
            assert attempt.attempt_no == 1
        else:
            assert attempt is None
        if not charged:
            if granted:
                assert active.state == ("unknown" if recovered else "dispatching")
            else:
                assert active.state == ("released" if recovered else "reserved")
            assert active.actual_amount is None
            assert not await db.scalar(select(ChargeLink))
            assert not await db.scalar(select(SpendEvent))
            assert not await db.scalar(select(DailySpendUser))
            return
        assert attempt
        event_id = uuid5(attempt.attempt_id, "model")
        charge = (await db.scalars(select(ChargeLink))).one()
        spend = (await db.scalars(select(SpendEvent))).one()
        assert charge.attempt_id == attempt.attempt_id
        assert charge.reservation_id == active.reservation_id
        assert charge.event_id == charge.spend_event_id == spend.event_id == event_id
        assert active.state in ("confirmed", "settled")
        if spend.settled_at:
            posted = spend.cost_usd
        else:
            assert spend.payload
            posted = Decimal(str(spend.payload["cost_usd"]))
        assert active.actual_amount == charge.amount == posted == Decimal("0.000144")
        daily = (await db.scalars(select(DailySpendUser))).one()
        assert daily.user_id == run.user_id and daily.org_id == trial.org_id
        assert daily.total_cost_usd == posted
        assert (daily.request_count, daily.total_tokens_in, daily.total_tokens_out) == (1, 13, 7)


async def assert_recovered_usage(lane: AgentLane, run_id: UUID, *, charged: bool) -> None:
    history = await lane.client.get(f"{lane.path}/runs?kind=agent")
    assert history.status_code == 200, history.text
    run = next(entry for entry in history.json() if entry["id"] == str(run_id))
    assert run["status"] == "failed" and run["reason_code"] == "evaluation_interrupted"
    usage = run["usage"]
    costs = "0.00014400" if charged else None
    assert usage["exact_cost_usd"] == costs
    assert usage["measured"] is charged
    trials = f"{lane.path}/runs/{run_id}/trials"
    listing = await lane.client.get(trials)
    assert listing.status_code == 200, listing.text
    (trial,) = listing.json()
    detail = await lane.client.get(f"{trials}/{trial['id']}")
    assert detail.status_code == 200, detail.text
    for row in (trial, detail.json()):
        assert row["status"] == "unmeasured" and row["passed"] is None
        assert row["reason_code"] == "evaluation_interrupted"
        assert row["cost_usd"] == costs
    if charged:
        for row in (usage, trial, detail.json()):
            assert (row["model_calls"], row["tokens_in"], row["tokens_out"]) == (1, 13, 7)


async def late_receipt(lane: AgentLane, record: dict):
    attempt_id = UUID(record["attempt_id"])
    call = ModelCharge(
        uuid5(attempt_id, "model"),
        record["usage"]["input_tokens"],
        record["usage"]["output_tokens"],
        float(record["cost"]),
        usage_date=datetime.fromisoformat(record["stamp"]).date(),
    )
    async with tenant_session(lane.ctx, maker=lane.sessions) as db:
        result = await reconcile(
            db, attempt_id, Evidence("charged", record["slot"]), (Line.measured(call),)
        )
        await db.commit()
        assert result.effect_state == "completed" and result.actual == Decimal("0.000144")


@pytest.mark.parametrize("phase", ["before_commit", "granted", "sent", "reply"])
async def test_process_replacement_does_not_resend_or_charge_twice(agent_lane, monkeypatch, phase):
    from app.skills.intake import agent_run

    monkeypatch.setattr(agent_run, "evaluation_sandbox_reason", AsyncMock(return_value=None))
    lane = agent_lane
    run_id = await lane.submit()
    replacement = SkillEvaluationWorker()
    recovered = asyncio.Event()
    reconcile_stale = SkillEvaluationWorker.reconcile_stale_runs

    async def recover(self, *args, **kwargs):
        count = await reconcile_stale(self, *args, **kwargs)
        if self is replacement:
            recovered.set()
        return count

    monkeypatch.setattr(SkillEvaluationWorker, "reconcile_stale_runs", recover)
    child = await start_owner(lane, phase)
    try:
        record = await wait_for_phase(child, phase)
        assert record["slot"] == "agent/0/0/with_skill/0"
        assert not await replacement.start(lane.sessions, reconcile_stale=True)
        assert replacement.standby
        await assert_live_owner(lane, run_id)
        pinned = await pinned_run(run_id)
        assert await reconcile_stale(replacement, lane.sessions) == 0
        if phase == "sent":
            await lane.assert_transactions_closed()
        await assert_ledger(run_id, record)
        expected = {
            "attempt_id": record["attempt_id"],
            "slot": record["slot"],
            "model": "example-runner",
        }
        assert lane.sent() == ([expected] if phase in {"sent", "reply"} else [])
        child.kill()
        assert await child.wait() < 0
        async with asyncio.timeout(120):
            await recovered.wait()
        assert not replacement.standby
        async with lane.sessions() as db:
            assert await ownership.claim_recovery(db, run_id)
        await assert_ledger(run_id, record, recovered=True)
        if phase == "reply":
            assert record["usage"] == {"input_tokens": 13, "output_tokens": 7}
            await assert_recovered_usage(lane, run_id, charged=False)
            await asyncio.gather(late_receipt(lane, record), late_receipt(lane, record))
            await assert_recovered_usage(lane, run_id, charged=True)
            async with tenant_session(lane.ctx, maker=lane.sessions) as db:
                (event,) = await usage_for_run(db, lane.ctx, run_id)
                assert (event["slot"], event["attempt_id"]) == (
                    record["slot"],
                    record["attempt_id"],
                )
                assert (event["tokens_in"], event["tokens_out"]) == (13, 7)
                assert event["cost_usd"] == "0.00014400"
        assert await replacement.reconcile_stale_runs(lane.sessions) == 0
        await assert_ledger(run_id, record, recovered=True, charged=phase == "reply")
        assert await pinned_run(run_id) == pinned
        assert lane.sent() == ([expected] if phase in {"sent", "reply"} else [])
    finally:
        if child.returncode is None:
            child.kill()
            await child.wait()
        await replacement.stop()
