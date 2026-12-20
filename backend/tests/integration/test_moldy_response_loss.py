"""A retry on a fresh database connection must recover the committed domain object."""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_runtime.trigger_calendar import capture, firing_scope
from app.agent_runtime.trigger_execution_claim import claim_trigger_run
from app.authz.org_context import OrgContext
from app.authz.runtime import legacy_service
from app.authz.scoping import private_scope_predicate
from app.authz.trigger_scope import personal_trigger_predicate, trigger_runs_of_owner
from app.credentials import service
from app.credentials.creation import CredentialCreation
from app.database import tenant_session
from app.models import Agent, AgentTrigger, AgentTriggerRun
from app.models.builder_session import BuilderSession
from app.models.moldy import MoldyOutbox, MoldyRequest, MoldyStep, MoldyWork
from app.schemas.builder import BuilderStatus
from app.schemas.moldy import (
    BriefingPlan,
    BriefingRequest,
    BriefingStatus,
    BuildArgs,
    BuildRequest,
    TaskArgs,
)
from app.services import builder_agent_finalization as builder
from app.services import moldy_briefings as briefing
from app.services.moldy_builder import draft
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import (
    actor,
)
from tests.authz.test_ag_ui_command_receipt_integration import (
    lab as lab,
)
from tests.authz.test_ag_ui_command_receipt_integration import (
    sessions as sessions,
)
from tests.integration.test_moldy_marker import _seed_task


async def test_agent_commit_response_lost_and_resumed_on_fresh_connection(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx = actor(lab, lab.tenant_a).context
    task = await _seed_task(lab, sessions, ctx)
    assert isinstance(task.typed_args, TaskArgs)
    request = BuildRequest(
        main=task.main,
        conversation_id=task.conversation_id,
        request_id=task.request_id,
        operation="agent.draft",
        typed_args=BuildArgs(instruction_ref=task.typed_args.instruction_ref),
    )
    owned = select(Agent.id).where(Agent.user_id == ctx.user_id, Agent.org_id == ctx.org_id)
    async with tenant_session(ctx, maker=sessions) as db:
        baseline = set(await db.scalars(owned))
        opened = await draft(db, ctx, legacy_service(), request)
        session = await db.get_one(BuilderSession, opened.session_id)
        session.status = BuilderStatus.PREVIEW
        session.draft_config = {
            "name": "Report",
            "name_ko": "보고서 도우미",
            "description": "정리",
            "system_prompt": "요약해 주세요.",
            "tools": [],
            "middlewares": [],
            "model_name": "gpt-4o-mini",
            "identity_mode": "per_user",
        }
        await db.commit()
    created: list[UUID] = []

    async def lose_reply(db: AsyncSession, agent_id: UUID, context: OrgContext) -> None:
        created.append(agent_id)
        raise ConnectionResetError("committed")

    with monkeypatch.context() as patches:
        patches.setattr(builder, "_load_confirmed_agent", lose_reply)
        with pytest.raises(ConnectionResetError, match="committed"):
            async with tenant_session(ctx, maker=sessions) as db:
                await builder.confirm_build(db, opened.session_id, ctx, authz=legacy_service())
    assert len(created) == 1
    async with tenant_session(ctx, maker=sessions) as db:
        restored = await draft(db, ctx, legacy_service(), request)
        assert restored.agent_id == created[0]
        assert (
            restored.session_id == opened.session_id and restored.status == BuilderStatus.COMPLETED
        )
        assert (await db.get_one(MoldyWork, opened.work_id)).state == "completed"
        step = (
            await db.scalars(select(MoldyStep).where(MoldyStep.work_id == opened.work_id))
        ).one()
        assert step.source_ref == opened.session_id
    async with tenant_session(ctx, maker=sessions) as db:
        replay = await builder.confirm_build(db, opened.session_id, ctx, authz=legacy_service())
        assert replay.id == created[0]
        assert replay.name == "보고서 도우미" and replay.id not in baseline
        assert set(await db.scalars(owned)) == baseline | set(created)


@dataclass
class Calendar:
    ctx: OrgContext
    sessions: async_sessionmaker[AsyncSession]
    command: Callable[..., BriefingRequest]
    confirm: BriefingRequest
    plan: BriefingPlan
    trigger_id: UUID
    clock: dict[str, Any]
    now: datetime
    requests: list[str]
    lose_first: bool = False
    hold_first: bool = False
    received: asyncio.Event = field(default_factory=asyncio.Event)
    release: asyncio.Event = field(default_factory=asyncio.Event)

    @property
    def reads(self) -> int:
        return sum(url.endswith("/events") for url in self.requests)

    async def claim(
        self, clock: dict[str, Any], *, firing_id: UUID | None = None
    ) -> AgentTriggerRun | None:
        async with tenant_session(self.ctx, maker=self.sessions) as db:
            with firing_scope(clock):
                run = await claim_trigger_run(
                    db,
                    str(self.trigger_id),
                    self.trigger_id,
                    force=False,
                    firing_id=firing_id or uuid4(),
                )
            assert run is None or isinstance(run, AgentTriggerRun)
            await db.commit()
            return run

    async def status(self, request: BriefingRequest | None = None) -> BriefingStatus:
        async with tenant_session(self.ctx, maker=self.sessions) as db:
            (view,) = (
                await briefing.command(
                    db, self.ctx, legacy_service(), request or self.command("list")
                )
            ).briefings
            return view

    async def approve(self, revision: int) -> dict[str, Any]:
        args = {
            "trigger_id": self.trigger_id,
            "revision": revision,
            "plan": self.plan.model_copy(update={"local_time": "10:30"}),
        }
        async with tenant_session(self.ctx, maker=self.sessions) as db:
            card = await briefing.command(
                db, self.ctx, legacy_service(), self.command("preview", **args)
            )
        assert card.confirmation_id and card.next_at
        accepted = await self.status(
            self.command("confirm", confirmation_id=card.confirmation_id, **args)
        )
        assert accepted.trigger_id == self.trigger_id and accepted.active
        assert accepted.plan == args["plan"] and accepted.revision == revision + 1
        assert accepted.next_at == card.next_at
        assert datetime.fromisoformat(card.next_at) > self.now
        return {**self.clock, "revision": accepted.revision, "instant": card.next_at}


@pytest.fixture
async def calendar(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch: pytest.MonkeyPatch
) -> Calendar:
    ctx = actor(lab, lab.tenant_a).context
    task = await _seed_task(lab, sessions, ctx)
    async with tenant_session(ctx, maker=sessions) as db:
        cred = await service.create(
            db,
            CredentialCreation(
                definition_key="google_calendar_read_oauth2",
                name="개인",
                data={"client_id": "example", "client_secret": "fixture"},
            ),
            ctx,
        )
        cred.status = "active"
        await db.commit()
        cid = cred.id
        revision = cred.connection_revision

    requests: list[str] = []

    def provider(request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == "www.googleapis.com"
        requests.append(request.url.path)
        if request.url.path.endswith("calendarList"):
            return httpx.Response(
                200, json={"items": [{"id": "primary", "summary": "Work", "accessRole": "owner"}]}
            )
        assert request.url.path.endswith("/primary/events")
        return httpx.Response(200, json={"items": []})

    @asynccontextmanager
    async def reader(
        db: AsyncSession,
        context: OrgContext,
        credential_id: UUID,
        *,
        expected_revision: str | None = None,
    ) -> AsyncIterator[httpx.AsyncClient]:
        assert context.user_id == ctx.user_id and credential_id == cid
        if expected_revision is not None:
            assert expected_revision == revision
        async with httpx.AsyncClient(transport=httpx.MockTransport(provider)) as client:
            before = len(requests)
            yield client
            if any(path.endswith("/events") for path in requests[before:]) and case.reads == 1:
                case.received.set()
                if case.lose_first:
                    raise ConnectionResetError("received")
                if case.hold_first:
                    await case.release.wait()

    monkeypatch.setattr(briefing, "calendar_reader", reader)

    def command(operation: str, **values: object) -> BriefingRequest:
        return BriefingRequest.model_validate(
            {
                "main": task.main,
                "conversation_id": task.conversation_id,
                "request_id": uuid4(),
                "operation": operation,
                **values,
            }
        )

    request = command("calendars", credential_id=cid)
    async with tenant_session(ctx, maker=sessions) as db:
        choices = await briefing.command(db, ctx, legacy_service(), request)
        plan = BriefingPlan(
            credential_id=cid,
            calendar_ref=choices.calendars[0].ref,
            timezone="Asia/Seoul",
            local_time="09:00",
            recurrence="weekdays",
        )
    async with tenant_session(ctx, maker=sessions) as db:
        preview = command("preview", plan=plan)
        card = await briefing.command(db, ctx, legacy_service(), preview)
        assert card.confirmation_id is not None
    confirm = command("confirm", plan=plan, confirmation_id=card.confirmation_id)
    saved: list[UUID] = []

    async def interrupt_after_commit(db: AsyncSession, trigger: AgentTrigger) -> None:
        saved.append(trigger.id)
        raise ConnectionResetError("saved")

    with monkeypatch.context() as patches:
        patches.setattr(briefing, "sync_scheduler_for_trigger", interrupt_after_commit)
        with pytest.raises(ConnectionResetError, match="saved"):
            async with tenant_session(ctx, maker=sessions) as db:
                await briefing.command(db, ctx, legacy_service(), confirm)
    assert len(saved) == 1
    async with tenant_session(ctx, maker=sessions) as db:
        recovered = await briefing.command(db, ctx, legacy_service(), confirm)
        (view,) = recovered.briefings
        assert view.active and view.revision == 1 and view.trigger_id == saved[0]
        assert view.next_at
        trigger = (
            await db.scalars(select(AgentTrigger).where(personal_trigger_predicate(ctx)))
        ).one()
        assert trigger.id == view.trigger_id
        instant = datetime.fromisoformat(view.next_at)
        clock = capture(instant, trigger.schedule_config)
        assert clock is not None
    case = Calendar(ctx, sessions, command, confirm, plan, saved[0], clock, instant, requests)
    assert case.reads == 0
    monkeypatch.setattr(briefing, "now_utc", lambda: case.now)
    return case


@pytest.mark.parametrize("before_publish", [False, True])
async def test_calendar_commit_and_firing_survive_lost_replies(
    before_publish: bool, calendar: Calendar
) -> None:
    case = calendar
    case.lose_first = before_publish
    first_id = uuid4()

    async def disconnect() -> None:
        published = await case.claim(case.clock, firing_id=first_id)
        assert published is not None and published.status == "success"
        raise ConnectionResetError("published")

    with pytest.raises(ConnectionResetError, match="received" if before_publish else "published"):
        await disconnect()
    assert case.reads == 1
    request_count = len(case.requests)
    instant = case.now
    for delay in [timedelta(), timedelta(minutes=29, seconds=59)]:
        case.now = instant + delay
        for firing_id in [first_id, uuid4()]:
            replay = await case.claim(case.clock, firing_id=firing_id)
            assert replay is not None and replay.id == first_id
            if before_publish:
                assert replay.status == "running" and replay.output_preview is None
            else:
                assert replay.status == "success" and replay.output_preview == "오늘 일정 없음"
            row = await case.status()
            assert row.result_ref == first_id and row.active
            assert row.summary == (None if before_publish else "오늘 일정 없음")
    assert len(case.requests) == request_count
    ctx = case.ctx
    runs = select(AgentTriggerRun.id).where(trigger_runs_of_owner(case.trigger_id, ctx.user_id))
    notices = select(MoldyOutbox.source_ref).where(private_scope_predicate(MoldyOutbox, ctx))
    receipts = select(MoldyRequest.target_id).where(
        private_scope_predicate(MoldyRequest, ctx), MoldyRequest.operation == "briefing.fire"
    )
    async with tenant_session(ctx, maker=case.sessions) as db:
        assert (await db.scalars(runs)).one() == first_id
        assert list(await db.scalars(notices)) == ([] if before_publish else [first_id])
        assert (await db.scalars(receipts)).one() == first_id

    later = briefing.next_at(case.plan, instant)
    case.now = later
    if not before_publish:
        original = await case.claim(case.clock)
        assert original is not None and original.id == first_id
        assert original.status == "success" and original.output_preview == "오늘 일정 없음"
        assert len(case.requests) == request_count
        return

    check = {**case.clock, "instant": later.isoformat()}
    async with asyncio.timeout(15):
        await asyncio.gather(case.claim(check), case.claim(check))
    paused = await case.status()
    assert not paused.active and paused.last_status == "failed" and paused.reason == "unavailable"
    assert paused.next_at is None and paused.revision == 2
    assert paused.result_ref == first_id and paused.summary is None
    assert await case.status(case.confirm) == paused
    assert await case.claim(check) is None
    async with tenant_session(ctx, maker=case.sessions) as db:
        old = await db.get_one(AgentTriggerRun, first_id)
        assert old.status == "failed" and old.finished_at is not None
        assert old.conversation_id is None and old.output_preview is None
        assert (await db.scalars(runs)).one() == first_id
        assert (await db.scalars(receipts)).one() == first_id
        assert not (await db.scalars(notices)).all()
        trigger = await db.get_one(AgentTrigger, case.trigger_id)
        assert trigger.failure_count == 1 and trigger.run_count == 0
    assert len(case.requests) == request_count and case.reads == 1
    fresh = await case.approve(paused.revision)
    assert await case.claim(check) is None and case.reads == 1
    case.now = datetime.fromisoformat(fresh["instant"])
    result = await case.claim(fresh)
    assert result is not None and result.id != first_id and result.status == "success"
    replay = await case.claim(fresh)
    assert replay is not None and replay.id == result.id and case.reads == 2
    async with tenant_session(ctx, maker=case.sessions) as db:
        assert (await db.scalars(notices)).one() == result.id
        assert (
            set(await db.scalars(runs)) == set(await db.scalars(receipts)) == {first_id, result.id}
        )


@pytest.mark.parametrize("change", ["edit", "pause", "timeout"])
async def test_old_response_cannot_block_or_replace_next_approval(
    calendar: Calendar, change: str
) -> None:
    case = calendar
    case.hold_first = True
    old_id = uuid4()
    async with asyncio.timeout(20), asyncio.TaskGroup() as tasks:
        old = tasks.create_task(case.claim(case.clock, firing_id=old_id))
        await case.received.wait()
        assert case.reads == 1
        if change == "pause":
            pause = case.command("pause", trigger_id=case.trigger_id, revision=1)
            assert not (await case.status(pause)).active
        if change == "timeout":
            case.now += timedelta(minutes=30)
            await case.claim(case.clock)
            assert not (await case.status()).active
        fresh = await case.approve(1 if change == "edit" else 2)
        case.now = datetime.fromisoformat(fresh["instant"])
        assert await case.claim(case.clock) is None
        newer = await case.claim(fresh)
        assert newer is not None and newer.status == "success" and newer.id != old_id
        expected = await case.status()
        assert expected.result_ref == newer.id and expected.last_status == "success"
        case.release.set()
    prior = old.result()
    assert prior is not None and prior.id == old_id
    assert prior.status == ("failed" if change == "timeout" else "skipped")
    assert prior.reason_code == ("unavailable" if change == "timeout" else "briefing_changed")
    assert prior.finished_at and prior.output_preview is None and prior.conversation_id is None
    assert await case.status() == expected and case.reads == 2
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        trigger = await db.get_one(AgentTrigger, case.trigger_id)
        assert trigger.run_count == 1 and trigger.failure_count == 0
        assert trigger.last_run_at == newer.finished_at
        notices = select(MoldyOutbox.source_ref).where(
            private_scope_predicate(MoldyOutbox, case.ctx)
        )
        assert (await db.scalars(notices)).one() == newer.id


async def test_expired_read_cannot_publish_its_late_result(calendar: Calendar) -> None:
    case = calendar
    case.hold_first = True
    async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
        response = tasks.create_task(case.claim(case.clock))
        await case.received.wait()
        case.now += timedelta(minutes=30)
        case.release.set()
    run = response.result()
    assert run is not None and run.status == "failed" and run.reason_code == "unavailable"
    assert run.conversation_id is None and run.output_preview is None
    status = await case.status()
    assert not status.active and status.result_ref == run.id and not status.summary
    assert case.reads == 1
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        assert not await db.scalar(
            select(MoldyOutbox.id).where(private_scope_predicate(MoldyOutbox, case.ctx))
        )


async def _restrict(
    case: Calendar, monkeypatch: pytest.MonkeyPatch, boundary: str, *, enabled: bool
) -> None:
    from app.authz import runtime
    from app.feature_settings import MOLDY_MAIN, with_feature
    from app.models.moldy import MoldyProfile
    from app.models.organization import Organization
    from tests.authz.agent_route_fixture import enforce

    ctx = case.ctx
    async with tenant_session(ctx, maker=case.sessions) as db:
        if boundary == "off":
            org = await db.get_one(Organization, ctx.org_id)
            org.settings = with_feature(org.settings, MOLDY_MAIN, False if enabled else None)
        elif boundary == "generation":
            profile = (
                await db.scalars(
                    select(MoldyProfile).where(private_scope_predicate(MoldyProfile, ctx))
                )
            ).one()
            assert enabled
            profile.main_generation += 1
        else:
            monkeypatch.setattr(runtime, "_current", enforce() if enabled else legacy_service())
        await db.commit()


@pytest.mark.parametrize("boundary", ["permission", "off", "generation"])
async def test_in_flight_response_is_discarded_after_a_boundary_change(
    calendar: Calendar, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    case = calendar
    case.hold_first = True
    async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
        old = tasks.create_task(case.claim(case.clock))
        await case.received.wait()
        await _restrict(case, monkeypatch, boundary, enabled=True)
        case.release.set()
    rejected = old.result()
    assert rejected and rejected.status == "skipped" and rejected.reason_code == "briefing_changed"
    assert rejected.conversation_id is None and rejected.output_preview is None
    assert rejected.finished_at is not None and case.reads == 1
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        trigger = await db.get_one(AgentTrigger, case.trigger_id)
        assert trigger.last_status is None and trigger.run_count == 0
        assert not await db.scalar(
            select(MoldyOutbox.id).where(private_scope_predicate(MoldyOutbox, case.ctx))
        )


@pytest.mark.parametrize("boundary", ["permission", "off", "generation"])
async def test_recovery_requires_the_current_owner_and_main(
    calendar: Calendar, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    case = calendar
    case.lose_first = True
    first_id = uuid4()
    with pytest.raises(ConnectionResetError, match="received"):
        await case.claim(case.clock, firing_id=first_id)
    count = len(case.requests)
    ctx = case.ctx
    await _restrict(case, monkeypatch, boundary, enabled=True)
    assert await case.claim(case.clock) is None
    assert await case.claim(case.clock, firing_id=first_id) is None
    later = briefing.next_at(case.plan, case.now)
    check = {**case.clock, "instant": later.isoformat()}
    case.now = later
    assert await case.claim(check) is None
    assert await case.claim(case.clock) is None
    assert await case.claim(case.clock, firing_id=first_id) is None
    async with tenant_session(ctx, maker=case.sessions) as db:
        trigger = await db.get_one(AgentTrigger, case.trigger_id)
        run = await db.get_one(AgentTriggerRun, first_id)
        assert trigger.status == "active" and trigger.failure_count == 0
        assert run.status == "running" and run.output_preview is None and run.finished_at is None
        assert not await db.scalar(
            select(MoldyOutbox.id).where(private_scope_predicate(MoldyOutbox, ctx))
        )
    assert len(case.requests) == count
    if boundary == "generation":
        return
    await _restrict(case, monkeypatch, boundary, enabled=False)
    assert await case.claim(check) is None
    restored = await case.status()
    assert (
        not restored.active and restored.reason == "unavailable" and restored.result_ref == first_id
    )
    assert len(case.requests) == count


@pytest.mark.parametrize(
    "conflict",
    [
        "owner",
        "receipt",
        "digest",
        "generation",
        "status",
        "source",
        "result",
        "error",
        "notice",
        "decision",
    ],
)
async def test_recovery_never_closes_a_run_without_matching_unpublished_read(
    calendar: Calendar, lab: RlsLab, conflict: str
) -> None:
    from app.services.moldy_sessions import owner

    case = calendar
    case.lose_first = True
    first_id = uuid4()
    with pytest.raises(ConnectionResetError, match="received"):
        await case.claim(case.clock, firing_id=first_id)
    count = len(case.requests)
    ctx = case.ctx
    other = actor(lab, lab.tenant_a).context if conflict == "owner" else None
    async with tenant_session(ctx, maker=case.sessions) as db:
        receipt = (
            await db.scalars(
                select(MoldyRequest).where(
                    private_scope_predicate(MoldyRequest, ctx),
                    MoldyRequest.operation == "briefing.fire",
                )
            )
        ).one()
        previous = await db.get_one(AgentTriggerRun, first_id)
        match conflict:
            case "owner":
                assert other
                previous.user_id = other.user_id
            case "receipt":
                receipt.request_id = uuid4()
            case "digest":
                receipt.request_hash = "0" * 64
            case "generation":
                receipt.main_generation = -1
            case "status":
                previous.status = "waiting"
            case "source":
                previous.source = "run_now"
            case "result":
                previous.output_preview = "saved"
            case "error":
                previous.error_message = "existing error"
            case "decision":
                trigger = await db.get_one(AgentTrigger, case.trigger_id)
                work_id = UUID(trigger.schedule_config[briefing.KEY]["work_id"])
                (step,) = (
                    await db.scalars(select(MoldyStep).where(MoldyStep.work_id == work_id))
                ).all()
                step.state = "cancelled"
            case "notice":
                trigger = await db.get_one(AgentTrigger, case.trigger_id)
                work_id = UUID(trigger.schedule_config[briefing.KEY]["work_id"])
                db.add(
                    MoldyOutbox(
                        **owner(ctx),
                        work_id=work_id,
                        source_ref=first_id,
                        kind="briefing",
                        revision=1,
                    )
                )
        await db.commit()
    later = briefing.next_at(case.plan, case.now)
    case.now = later
    assert await case.claim({**case.clock, "instant": later.isoformat()}) is None
    async with tenant_session(ctx, maker=case.sessions) as db:
        trigger = await db.get_one(AgentTrigger, case.trigger_id)
        current = await db.get_one(AgentTriggerRun, first_id)
        assert (
            current.status == previous.status and current.output_preview == previous.output_preview
        )
        assert current.error_message == previous.error_message
        assert current.finished_at is None and current.conversation_id is None
        assert trigger.failure_count == trigger.run_count == 0 and trigger.status == "active"
        assert (
            await db.scalars(
                select(AgentTriggerRun.id).where(AgentTriggerRun.trigger_id == trigger.id)
            )
        ).one() == first_id
    assert len(case.requests) == count


@pytest.mark.parametrize("change", ["disabled", "replaced"])
async def test_interrupted_read_rechecks_calendar_without_calling_provider(
    calendar: Calendar, change: str
) -> None:
    from app.models.credential import Credential

    case = calendar
    case.lose_first = True
    first_id = uuid4()
    with pytest.raises(ConnectionResetError, match="received"):
        await case.claim(case.clock, firing_id=first_id)
    count = len(case.requests)
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        credential = await db.get_one(Credential, case.plan.credential_id)
        if change == "disabled":
            credential.status = "disabled"
        else:
            credential.updated_at += timedelta(minutes=1)
        await db.commit()
    case.now = briefing.next_at(case.plan, case.now)
    await case.claim({**case.clock, "instant": case.now.isoformat()})
    view = await case.status()
    assert not view.active and view.result_ref == first_id and not view.summary
    assert view.reason == ("reconnect" if change == "disabled" else "reconfirm")
    assert len(case.requests) == count


async def test_claim_discards_the_schedule_revision_cached_before_locking(
    calendar: Calendar,
) -> None:
    case = calendar
    async with tenant_session(case.ctx, maker=case.sessions) as waiting:
        cached = await waiting.get_one(AgentTrigger, case.trigger_id)
        assert cached.schedule_config[briefing.KEY]["revision"] == 1
        fresh = await case.approve(1)
        count = len(case.requests)
        with firing_scope(case.clock):
            refused = await claim_trigger_run(
                waiting, str(case.trigger_id), case.trigger_id, force=False, firing_id=uuid4()
            )
        await waiting.commit()
        assert refused is None and len(case.requests) == count
        assert not await waiting.scalar(
            select(AgentTriggerRun.id).where(AgentTriggerRun.trigger_id == case.trigger_id)
        )
    case.now = datetime.fromisoformat(fresh["instant"])
    run = await case.claim(fresh)
    assert run is not None and run.status == "success" and case.reads == 1


async def test_previous_revision_cannot_replace_an_already_started_approval(
    calendar: Calendar,
) -> None:
    case = calendar
    first = await case.claim(case.clock)
    assert first is not None and first.status == "success"
    next_clock = await case.approve(1)
    case.now = datetime.fromisoformat(next_clock["instant"])
    request_count = len(case.requests)
    assert await case.claim(case.clock, firing_id=first.id) is None
    assert await case.claim(next_clock, firing_id=first.id) is None
    assert len(case.requests) == request_count
    issued = await case.claim(next_clock)
    assert issued is not None and issued.status == "success" and issued.id != first.id
    assert case.reads == 2 and (await case.status()).result_ref == issued.id


@pytest.mark.parametrize("published", [False, True])
async def test_replacement_worker_recovers_the_original_firing_from_the_postgres_queue(
    calendar: Calendar, monkeypatch: pytest.MonkeyPatch, published: bool
) -> None:
    from app.agent_runtime import trigger_executor
    from app.config import settings
    from app.conversation_runs.site import TRIGGER_JOB
    from app.conversation_runs.triggers import scheduled_request
    from app.database import platform_session
    from app.jobs import registry
    from app.jobs import service as queue
    from app.jobs.worker import Worker
    from app.models.job import Job
    from app.scheduler import build_trigger_schedule_fingerprint

    case = calendar
    monkeypatch.setattr(registry, "_TYPES", dict(registry._TYPES))
    monkeypatch.setattr(trigger_executor, "async_session", case.sessions)
    replacement = Worker(
        worker_id="moldy-eg-e-replacement", maker=case.sessions, concurrency=1, types=(TRIGGER_JOB,)
    )

    async def enqueue(clock: dict[str, Any]) -> UUID:
        async with tenant_session(case.ctx, maker=case.sessions) as db:
            trigger = await db.get_one(AgentTrigger, case.trigger_id)
            fingerprint = build_trigger_schedule_fingerprint(
                trigger.trigger_type, trigger.schedule_config
            )
            with firing_scope(clock):
                request = scheduled_request(trigger.id, fingerprint)
            job = await queue.enqueue(db, case.ctx, request, actor_id=case.ctx.user_id)
            await db.commit()
            return job.id

    async def drain(job_id: UUID) -> Job:
        async with asyncio.timeout(15):
            assert await replacement.run_once() == 1
            await replacement.drain()
        async with tenant_session(case.ctx, maker=case.sessions) as db:
            job = await db.get_one(Job, job_id)
            assert job.state == "succeeded" and job.result
            return job

    first_id = await enqueue(case.clock)
    async with platform_session("jobs.worker", maker=case.sessions) as db:
        claim = await queue.claim(
            db,
            worker_id="moldy-eg-e-lost",
            types=(TRIGGER_JOB,),
            lease={TRIGGER_JOB: settings.chat_run_job_lease_seconds},
        )
        assert claim is not None and claim.job_id == first_id
    assert await trigger_executor._trigger_tenant(case.trigger_id) == case.ctx
    case.lose_first = not published
    with firing_scope(case.clock):
        if published:
            run = await trigger_executor.execute_trigger(str(case.trigger_id), firing_id=first_id)
            assert run is not None and run.status == "success"
        else:
            with pytest.raises(ConnectionResetError, match="received"):
                await trigger_executor.execute_trigger(str(case.trigger_id), firing_id=first_id)
    assert case.reads == 1
    count = len(case.requests)
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        lost = await db.get_one(Job, first_id)
        assert lost.progress_note == f"run:{first_id}" and lost.state == "running"
        lost.lease_until = queue.now() - timedelta(seconds=1)
        await db.commit()
    replay = await drain(first_id)
    assert replay.attempts == 2 and replay.result == {
        "trigger_run_id": str(first_id),
        "status": "success" if published else "running",
        "repeated": True,
    }
    assert len(case.requests) == count
    original = await case.status()
    assert original.active and original.result_ref == first_id
    assert original.summary == ("오늘 일정 없음" if published else None)
    if published:
        return

    case.now = briefing.next_at(case.plan, case.now)
    check = {**case.clock, "instant": case.now.isoformat()}
    skipped = await drain(await enqueue(check))
    assert skipped.result == {"trigger_run_id": None, "status": "skipped"}
    paused = await case.status()
    assert paused.result_ref == first_id and not paused.active
    assert paused.last_status == "failed" and paused.reason == "unavailable"
    assert len(case.requests) == count
    fresh = await case.approve(paused.revision)
    case.now = datetime.fromisoformat(fresh["instant"])
    scheduled = await drain(await enqueue(fresh))
    assert scheduled.result == {"trigger_run_id": str(scheduled.id), "status": "success"}
    assert (await case.status()).result_ref == scheduled.id and case.reads == 2


async def test_response_deadline_is_measured_from_the_approved_slot(calendar: Calendar) -> None:
    case = calendar
    instant = case.now
    case.now += timedelta(minutes=29, seconds=59)
    case.lose_first = True
    with pytest.raises(ConnectionResetError, match="received"):
        await case.claim(case.clock)
    pending = await case.claim(case.clock)
    assert pending is not None and pending.status == "running"
    count = len(case.requests)
    case.now = instant + timedelta(minutes=30)
    expired = await case.claim(case.clock)
    assert expired and expired.id == pending.id and expired.status == "failed"
    assert expired.reason_code == "unavailable" and len(case.requests) == count


async def test_retiring_a_main_during_the_read_closes_only_its_previous_run(
    calendar: Calendar,
) -> None:
    from app.models.conversation import Conversation
    from app.services.moldy_retention import lock_main_profile, pause_owned_briefings, release_main

    case = calendar
    case.hold_first = True
    async with asyncio.timeout(15), asyncio.TaskGroup() as tasks:
        old = tasks.create_task(case.claim(case.clock))
        await case.received.wait()
        async with tenant_session(case.ctx, maker=case.sessions) as db:
            cid = case.confirm.conversation_id
            profile = await lock_main_profile(db, cid, case.ctx)
            assert profile is not None and await pause_owned_briefings(db, profile)
            await release_main(db, profile, await db.get_one(Conversation, cid))
            await db.commit()
        case.release.set()
    prior = old.result()
    assert prior and prior.status == "skipped" and prior.reason_code == "briefing_changed"
    assert prior.conversation_id is None and not prior.output_preview
    assert await case.claim(case.clock) is None and case.reads == 1
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        trigger = await db.get_one(AgentTrigger, case.trigger_id)
        assert trigger.status == "paused" and trigger.last_status is None
        assert not await db.scalar(
            select(MoldyOutbox.id).where(private_scope_predicate(MoldyOutbox, case.ctx))
        )


async def test_briefing_two_tabs_decide_once(
    calendar: Calendar, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sqlalchemy import func

    from app.exceptions import AppError
    from app.models.moldy import MoldyConfirmation

    case = calendar
    args = {
        "trigger_id": case.trigger_id,
        "revision": 1,
        "plan": case.plan.model_copy(update={"local_time": "11:00"}),
    }
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        card = await briefing.command(
            db, case.ctx, legacy_service(), case.command("preview", **args)
        )
    assert card.confirmation_id
    commands = [
        case.command("confirm", confirmation_id=card.confirmation_id, **args),
        case.command("reject", confirmation_id=card.confirmation_id),
    ]
    syncs: list[UUID] = []

    async def sync(db: AsyncSession, trigger: AgentTrigger) -> None:
        syncs.append(trigger.id)

    monkeypatch.setattr(briefing, "sync_scheduler_for_trigger", sync)
    before = list(case.requests)
    gate = asyncio.Barrier(2)
    connections: set[int] = set()

    async def submit(command: BriefingRequest) -> int:
        async with tenant_session(case.ctx, maker=case.sessions) as db:
            connections.add(int((await db.execute(select(func.pg_backend_pid()))).scalar_one()))
            await asyncio.wait_for(gate.wait(), 10)
            try:
                await briefing.command(db, case.ctx, legacy_service(), command)
            except AppError as error:
                return error.status
            return 200

    results = await asyncio.gather(*(submit(command) for command in commands))
    assert len(connections) == 2 and sorted(results) == [200, 409]
    winner = commands[results.index(200)]
    approved = winner.operation == "confirm"
    replay = await case.status(winner)
    assert replay.revision == (2 if approved else 1)
    assert replay.plan == (args["plan"] if approved else case.plan)
    with pytest.raises(AppError) as error:
        await case.status(winner.model_copy(update={"confirmation_id": uuid4()}))
    assert error.value.status == 409
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        approval = await db.get_one(MoldyConfirmation, card.confirmation_id)
        assert approval.decision == winner.operation and approval.decided_at
        step = await db.get_one(MoldyStep, approval.step_id)
        work = await db.get_one(MoldyWork, step.work_id)
        assert step.state == work.state == ("completed" if approved else "cancelled")
        assert step.source_ref == (case.trigger_id if approved else None)
        receipt = (
            await db.scalars(
                select(MoldyRequest).where(
                    private_scope_predicate(MoldyRequest, case.ctx),
                    MoldyRequest.request_id.in_([c.request_id for c in commands]),
                )
            )
        ).one()
        assert receipt.request_id == winner.request_id
        assert receipt.target_id == (case.trigger_id if approved else approval.id)
        assert (
            await db.scalars(select(AgentTrigger.id).where(personal_trigger_predicate(case.ctx)))
        ).one() == case.trigger_id
    assert syncs == ([case.trigger_id] if approved else [])
    assert case.requests == before and not case.reads


async def test_briefing_old_revision_cannot_be_decided_after_edit(calendar: Calendar) -> None:
    from app.exceptions import AppError
    from app.models.moldy import MoldyConfirmation

    case = calendar
    args = {"trigger_id": case.trigger_id, "revision": 1, "plan": case.plan}
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        stale = await briefing.command(
            db, case.ctx, legacy_service(), case.command("preview", **args)
        )
    assert stale.confirmation_id
    await case.approve(1)
    before = list(case.requests)
    for command in (
        case.command("confirm", confirmation_id=stale.confirmation_id, **args),
        case.command("reject", confirmation_id=stale.confirmation_id),
    ):
        with pytest.raises(AppError) as error:
            await case.status(command)
        assert error.value.status == 409
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        assert (await db.get_one(MoldyConfirmation, stale.confirmation_id)).decision is None
    assert (await case.status()).revision == 2
    assert case.requests == before


async def test_same_tool_revision_confirm_against_reject(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    from sqlalchemy import func

    from app.exceptions import AppError
    from app.models.mcp_server import McpServer
    from app.models.mcp_tool import AgentMcpToolLink, McpTool
    from app.models.moldy import MoldyConfirmation
    from app.schemas.moldy import LinkRequest
    from app.services.moldy_candidates import exact_targets
    from app.services.moldy_links import change_link

    ctx = actor(lab, lab.tenant_a).context
    task = await _seed_task(lab, sessions, ctx)
    authz = legacy_service()
    async with tenant_session(ctx, maker=sessions) as db:
        server = McpServer(
            user_id=ctx.user_id,
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            name="업무",
            transport="streamable_http",
            url="https://gateway.example.test/mcp",
        )
        db.add(server)
        await db.flush()
        tool = McpTool(
            server_id=server.id,
            name="list_upcoming",
            description="대기 중인 업무",
            input_schema={"type": "object"},
            annotations_json={"readOnlyHint": True},
        )
        db.add(tool)
        await db.commit()
        target = (await exact_targets(db, ctx, authz, {"mcp_tool"}))[("mcp_tool", tool.id)]
        review = LinkRequest(
            main=task.main,
            conversation_id=task.conversation_id,
            request_id=uuid4(),
            target_id=tool.id,
            kind="mcp_tool",
            revision=target.revision,
            operation="review",
        )
        card = await change_link(db, ctx, authz, review)
    gate = asyncio.Barrier(2)
    connections: set[int] = set()
    commands = [
        review.model_copy(
            update={"request_id": uuid4(), "operation": op, "confirmation_id": card.confirmation_id}
        )
        for op in ("confirm", "reject")
    ]

    async def decide(command: LinkRequest) -> int:
        async with tenant_session(ctx, maker=sessions) as db:
            connections.add(int((await db.execute(select(func.pg_backend_pid()))).scalar_one()))
            await asyncio.wait_for(gate.wait(), 10)
            try:
                await change_link(db, ctx, authz, command)
            except AppError as error:
                return error.status
            return 200

    results = await asyncio.gather(*(decide(c) for c in commands))
    assert len(connections) == 2 and sorted(results) == [200, 409]
    winner = commands[results.index(200)]
    approved = winner.operation == "confirm"
    async with tenant_session(ctx, maker=sessions) as db:
        result = await change_link(db, ctx, authz, winner)
        assert result.state == ("connected" if approved else "rejected")
        receipt = (
            await db.scalars(
                select(MoldyRequest).where(
                    private_scope_predicate(MoldyRequest, ctx),
                    MoldyRequest.request_id.in_([c.request_id for c in commands]),
                )
            )
        ).one()
        assert receipt.request_id == winner.request_id and receipt.target_id == card.confirmation_id
        decision = await db.get_one(MoldyConfirmation, card.confirmation_id)
        assert decision.decision == ("connect" if approved else "reject") and decision.decided_at
        step = await db.get_one(MoldyStep, decision.step_id)
        assert step.state == result.state
        links = (
            await db.scalars(
                select(AgentMcpToolLink.agent_id).where(AgentMcpToolLink.mcp_tool_id == target.id)
            )
        ).all()
        assert links == ([step.source_ref] if approved else [])


async def test_saved_calendar_keeps_approved_model_on_explicit_main_change(
    calendar: Calendar, lab: RlsLab
) -> None:
    from sqlalchemy import update

    from app.models import Model
    from tests.integration.test_moldy_marker import change_main_model

    case = calendar
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        trigger = await db.get_one(AgentTrigger, case.trigger_id)
        original = trigger.schedule_config
        old = (await db.get_one(Agent, trigger.agent_id)).model_id
    alternate = await change_main_model(lab, case.sessions, case.ctx)
    assert old != alternate
    async with tenant_session(case.ctx, maker=case.sessions) as db:
        assert (await db.get_one(AgentTrigger, case.trigger_id)).schedule_config == original
    run = await case.claim(case.clock)
    assert run and run.status == "success" and case.reads == 1
    with lab.admin.begin() as admin:
        admin.execute(update(Model).where(Model.id == old).values(is_visible=False))
    following = briefing.next_at(case.plan, case.now)
    case.now = following
    blocked = await case.claim({**case.clock, "instant": following.isoformat()})
    assert blocked and blocked.status == "failed" and blocked.reason_code == "reconfirm"
    assert not (await case.status()).active
    assert case.reads == 1
