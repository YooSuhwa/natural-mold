import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import UUID

import httpx
import pytest
from sqlalchemy import select

from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.config import settings
from app.llm_gateway import adapters
from app.models.execution_contract import Attempt, ChargeLink, Reservation
from app.models.organization import OrganizationMember, Tenant, TenantMember
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationCleanup as Cleanup
from app.models.skill_evaluation import SkillEvaluationRun as Run
from app.models.skill_evaluation import SkillEvaluationTrial as Trial
from app.models.spend_event import SpendEvent
from app.services.skill_evaluation_worker import SkillEvaluationWorker
from app.services.skill_evaluation_worker_tenants import company_session
from app.skills.intake import agent_budget, agent_plan, evidence
from app.skills.intake.agent_caller import AgentCaller
from tests.conftest import TestSession
from tests.integration.agent_evaluation_lane import AgentLane
from tests.integration.agent_evaluation_lane import agent_lane as agent_lane
from tests.integration.agent_evaluation_providers import RunningCommand, Upload, model_response


async def run_agent(lane: AgentLane, run_id: UUID):
    from app.skills.intake import agent_run

    with patch.object(agent_run, "evaluation_sandbox_reason", AsyncMock(return_value=None)):
        async with company_session(lane.ctx.tenant_id, lane.ctx.user_id, maker=lane.sessions) as db:
            await SkillEvaluationWorker().run_once(db, run_id, kind="agent")
            await db.commit()


async def change_conditions(lane: AgentLane, run_id: UUID, change, monkeypatch, *, stage: str):
    if change == "cancel":
        await lane.cancel(run_id)
        return
    if change == "permission":
        allowed = frozenset({(f"user:{lane.ctx.user_id}", "can_use", f"skill:{lane.skill_id}")})
        service = AuthzService(FakeAuthz(allowed=allowed), mode="enforce")
        monkeypatch.setattr("app.authz.runtime._current", service)
        return
    if change == "deadline":
        now = evidence.now() + timedelta(hours=2)
        monkeypatch.setattr(agent_plan, "now", lambda: now)
        return
    async with TestSession() as db:
        if change == "consent":
            run = await db.get_one(Run, run_id)
            assert run.run_config
            flag = {
                "start": "paid_consent",
                "reserve": "external_consent",
                "grant": "paid_consent",
                "send": "external_consent",
                "command": "command_consent",
            }[stage]
            run.run_config = {**run.run_config, flag: False}
        elif change == "organization":
            member = await db.get_one(OrganizationMember, (lane.ctx.org_id, lane.ctx.user_id))
            member.status = "suspended"
        elif change == "membership":
            seat = await db.get_one(TenantMember, (lane.ctx.tenant_id, lane.ctx.user_id))
            seat.status = "suspended"
        elif change == "approval":
            skill = await db.get_one(Skill, lane.skill_id)
            skill.approval_default = {"mode": "always"}
        elif change == "hash":
            skill = await db.get_one(Skill, lane.skill_id)
            assert skill.storage_path
            script = Path(settings.data_root) / skill.storage_path / "scripts/sum.py"
            assert script.is_file()
            script.write_bytes(b"print('updated')")
        else:
            tenant = await db.get_one(Tenant, lane.ctx.tenant_id)
            updated = dict(tenant.settings)
            if change == "stopped":
                policy = updated["skill_intake"]
                assert isinstance(policy, dict)
                updated["skill_intake"] = {**policy, "execution_stopped": True}
            else:
                assert change == "company"
                updated["skill_agent_evaluation"] = {"enabled": False, "revision": 1}
            tenant.settings = updated
        await db.commit()


@asynccontextmanager
async def pause(lane: AgentLane, run_id: UUID, ready: asyncio.Event):
    async with asyncio.timeout(120), asyncio.TaskGroup() as group:
        worker = group.create_task(run_agent(lane, run_id))
        reached = group.create_task(ready.wait())
        done, _ = await asyncio.wait({worker, reached}, return_when=asyncio.FIRST_COMPLETED)
        if reached not in done:
            async with TestSession() as db:
                run = await db.get_one(Run, run_id)
                pytest.fail(f"Worker stopped early ({run.status}, {run.error_message})")
        yield
    worker.result()


async def assert_stopped(run_id: UUID, change: str, *, stage: str):
    async with TestSession() as db:
        run = await db.get_one(Run, run_id)
        status = "cancelled" if change in ("cancel", "consent") else "failed"
        assert run.status == status and run.completed_at
        assert not run.cleanup_pending and not await db.scalar(select(Cleanup))
        run_dir = Path(settings.data_root) / "skill-evaluation-runs" / str(run_id)
        assert not run_dir.exists() and not run_dir.is_symlink()
        trial = (await db.scalars(select(Trial).filter_by(run_id=run_id))).one_or_none()
        if stage in ("start", "reserve"):
            assert not trial and not await db.scalar(select(Reservation))
        else:
            assert trial and trial.status == "unmeasured" and trial.passed is None
            if change == "deadline":
                assert trial.reason_code == "run_timeout"
            if status == "cancelled":
                assert trial.reason_code == "cancelled"
        attempt = (await db.scalars(select(Attempt))).one_or_none()
        holds = list(await db.scalars(select(Reservation)))
        if stage in ("sent", "send", "command"):
            assert attempt
            active = [hold for hold in holds if hold.effect_id == attempt.effect_id]
            assert len(active) == 1
            assert all(hold.state == "released" for hold in holds if hold not in active)
            if stage == "command":
                charge = (await db.scalars(select(ChargeLink))).one()
                spend = (await db.scalars(select(SpendEvent))).one()
                assert charge.attempt_id == attempt.attempt_id
                assert spend.event_id == charge.spend_event_id
                assert active[0].state in {"confirmed", "settled"}
                assert active[0].actual_amount == charge.amount == Decimal("0.000144")
                return
            assert active[0].state == "unknown"
        else:
            assert not attempt and all(hold.state == "released" for hold in holds)
        assert not await db.scalar(select(ChargeLink))
        assert not await db.scalar(select(SpendEvent))


@pytest.mark.parametrize("stage", ["start", "reserve", "grant", "send"])
@pytest.mark.parametrize("change", ["cancel", "consent", "permission"])
async def test_revoked_before_dispatch(agent_lane, stage, change, monkeypatch):
    lane = agent_lane
    run_id = await lane.submit()
    if stage == "start":
        await change_conditions(lane, run_id, change, monkeypatch, stage=stage)
        await run_agent(lane, run_id)
    else:
        owner, name = {
            "reserve": (agent_budget, "reserve_run"),
            "grant": (AgentCaller, "request"),
            "send": (AgentCaller, "_send"),
        }[stage]
        original = getattr(owner, name)
        ready, resume = asyncio.Event(), asyncio.Event()

        async def barrier(*args, **kwargs):
            ready.set()
            await resume.wait()
            return await original(*args, **kwargs)

        monkeypatch.setattr(owner, name, barrier)
        async with pause(lane, run_id, ready):
            await change_conditions(lane, run_id, change, monkeypatch, stage=stage)
            resume.set()
    assert not lane.sent()
    await assert_stopped(run_id, change, stage=stage)


async def test_cancelling_an_inflight_model_interrupts_the_request_and_holds_the_charge(
    agent_lane, monkeypatch
):
    lane = agent_lane
    run_id = await lane.submit()
    sent, interrupted = asyncio.Event(), asyncio.Event()

    async def provider(request) -> httpx.Response:
        assert not sent.is_set()
        sent.set()
        try:
            await asyncio.Event().wait()
            pytest.fail("The interrupted request received a response")
        except asyncio.CancelledError:
            interrupted.set()
            raise

    monkeypatch.setattr(
        adapters,
        "outbound_http_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )
    async with pause(lane, run_id, sent), asyncio.timeout(30):
        await lane.assert_transactions_closed()
        await lane.cancel(run_id)
        await interrupted.wait()
    await assert_stopped(run_id, "cancel", stage="sent")


def request_command(lane, monkeypatch):
    async def provider(request):
        with lane.events.open("a") as stream:
            print(json.dumps({"model": json.loads(request.content)["model"]}), file=stream)
        return model_response(command=True)

    monkeypatch.setattr(
        adapters,
        "outbound_http_client",
        lambda **kwargs: httpx.AsyncClient(transport=httpx.MockTransport(provider)),
    )


async def test_cancelling_an_inflight_command_retains_the_model_charge(agent_lane, monkeypatch):
    lane = agent_lane
    run_id = await lane.submit()
    command = RunningCommand(monkeypatch)
    request_command(lane, monkeypatch)
    async with pause(lane, run_id, command.started), asyncio.timeout(30):
        await lane.assert_transactions_closed()
        await lane.cancel(run_id)
        await command.interrupted.wait()
    assert command.closed and command.deleted
    assert lane.sent() == [{"model": "example-runner"}]
    await assert_stopped(run_id, "cancel", stage="command")


@pytest.mark.parametrize(
    "change",
    [
        "cancel",
        "permission",
        "stopped",
        "consent",
        "company",
        "approval",
        "hash",
        "deadline",
        "membership",
        "organization",
    ],
)
async def test_revoked_after_upload_does_not_start_a_command(agent_lane, change, monkeypatch):
    lane = agent_lane
    run_id = await lane.submit()
    upload = Upload(monkeypatch)

    request_command(lane, monkeypatch)
    async with pause(lane, run_id, upload.uploaded):
        await lane.assert_transactions_closed()
        async with TestSession() as db:
            entry = await db.get_one(Cleanup, upload.key)
            assert entry.run_id == run_id and entry.sandbox_id == upload.id
        await change_conditions(lane, run_id, change, monkeypatch, stage="command")
        upload.resume.set()
    assert upload.closed and upload.deleted and not upload.launched
    assert lane.sent() == [{"model": "example-runner"}]
    await assert_stopped(run_id, change, stage="command")
