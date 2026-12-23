"""A non-owner administrator can classify agents without reading private profiles."""

import asyncio
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import aliased

from app.authz.moldy_scope import unmanaged_agent
from app.authz.org_context import OrgContext
from app.authz.runtime import legacy_service
from app.database import tenant_session
from app.models import Agent, OrganizationMember
from app.models.moldy import MoldyProfile
from app.models.organization import OrganizationRoleGrant
from app.schemas.moldy import SessionRequest
from app.services.moldy_sessions import start_session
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


async def test_profile_and_marker_survive_owner_filter(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    creator = actor(lab, lab.tenant_a).context
    admin = actor(lab, lab.tenant_a).context
    foreign = actor(lab, lab.tenant_b).context
    with lab.admin.begin() as db:
        for org in (creator.org_id, admin.org_id):
            db.execute(
                sa.insert(OrganizationRoleGrant).values(
                    org_id=org,
                    tenant_id=creator.tenant_id,
                    role="admin",
                    principal_type="user",
                    principal_id=admin.user_id,
                )
            )
        db.execute(
            sa.insert(OrganizationMember).values(
                org_id=creator.org_id, tenant_id=creator.tenant_id, user_id=admin.user_id
            )
        )
        ordinary = db.execute(
            sa.update(Agent)
            .where(Agent.org_id == creator.org_id)
            .values(name="몰디")
            .returning(Agent.id)
        ).scalar_one()

    async def submit():
        async with tenant_session(creator, maker=sessions) as db:
            return await start_session(
                db,
                creator,
                legacy_service(),
                SessionRequest(
                    request_id=uuid4(), mode="main", intent="send", expected_generation=0
                ),
            )

    a, b = await asyncio.gather(submit(), submit())
    assert a.agent_id == b.agent_id and a.conversation_id == b.conversation_id
    alias = aliased(Agent)
    async with tenant_session(creator, maker=sessions) as db:
        assert await db.scalar(sa.select(MoldyProfile.agent_id)) == a.agent_id
        with pytest.raises(IntegrityError):
            await db.execute(
                sa.update(Agent).where(Agent.id == a.agent_id).values(is_moldy_managed=False)
            )
        await db.rollback()

    for ctx, expected in (
        (replace(admin, org_id=creator.org_id), [ordinary]),
        (admin, []),
        (foreign, []),
    ):
        async with tenant_session(ctx, maker=sessions) as db:
            assert await db.scalar(sa.select(MoldyProfile.id)) is None
            candidates = sa.select(alias.id).where(
                alias.org_id == ctx.org_id,
                alias.tenant_id == ctx.tenant_id,
                alias.id.in_([ordinary, a.agent_id]),
            )
            assert list(await db.scalars(candidates.where(unmanaged_agent(alias)))) == expected
            if expected:
                assert set(await db.scalars(candidates)) == {ordinary, a.agent_id}


async def _seed_task(lab, sessions, ctx):
    from app.models import Conversation, Model

    mid = uuid4()
    with lab.admin.begin() as db:
        db.execute(
            sa.insert(Model).values(
                id=mid, provider="openai", model_name="gpt-4o-mini", display_name="Mock"
            )
        )
    async with tenant_session(ctx, maker=sessions) as db:
        session = await start_session(
            db,
            ctx,
            legacy_service(),
            SessionRequest(
                request_id=uuid4(), mode="main", intent="send", expected_generation=0, model_id=mid
            ),
        )
        cid = session.conversation_id
        conv = await db.get_one(Conversation, cid)
        conv.source = "ui"
        await db.commit()
    return await _question_for_task(sessions, ctx, session)


async def _question_for_task(sessions, ctx, session):
    from app.models import ConversationRun, ConversationRunInput
    from app.schemas.moldy import MainContext, TaskArgs, WorkRequest
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.conversation_run_state import transition_run

    cid = session.execution_conversation_id
    async with tenant_session(ctx, maker=sessions) as db:
        accepted = await admit_chat_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=cid,
                root_agent_id=session.agent_id,
                context=ctx,
                source="chat",
                input_preview="source",
            ),
        )
        run = await db.get_one(ConversationRun, accepted.run_id)
        await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-parent")
        db.add(
            ConversationRunInput(
                conversation_id=cid,
                user_id=ctx.user_id,
                agent_id=session.agent_id,
                client_request_id=str(uuid4()),
                source="chat",
                run_id=run.id,
                status="claimed",
                position=1,
                input_payload={"messages": [{"role": "user", "content": "source"}]},
                attachment_ids=[],
            )
        )
        await transition_run(db, run, "completed")
        await db.commit()
    return WorkRequest(
        request_id=uuid4(),
        operation="task.start",
        conversation_id=cid,
        main=MainContext(
            main_conversation_id=session.main_conversation_id,
            main_generation=session.main_generation,
            context_revision=session.context_revision,
            checkpoint_id=session.checkpoint_id,
        ),
        typed_args=TaskArgs(instruction_ref=accepted.run_id, format="text"),
    )


async def test_self_task_is_atomic_across_two_rls_connections(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch
) -> None:
    from app.authz.independent_job_authority import require_job_authority
    from app.config import settings
    from app.models.moldy import MoldyWork
    from app.services.moldy_tasks import start_task
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    ctx = actor(lab, lab.tenant_a).context
    data = await _seed_task(lab, sessions, ctx)

    async def start():
        async with tenant_session(ctx, maker=sessions) as db:
            view, job = await start_task(db, ctx, data)
            await db.commit()
            return view, job

    left, right = await asyncio.gather(start(), start())
    assert left[0] == right[0]
    assert (left[1] is None) != (right[1] is None)
    job = left[1] or right[1]
    from app.services.independent_jobs import AcceptedJob

    assert isinstance(job, AcceptedJob)
    async with tenant_session(ctx, maker=sessions) as db:
        assert (await db.scalars(sa.select(MoldyWork.id))).one() == left[0].work_id
        await require_job_authority(db, job.job, ctx)
        await db.commit()

    from sqlalchemy.exc import DBAPIError

    from app.models import ConversationRun
    from app.models.moldy import MoldyStep
    from app.services.conversation_run_state import transition_run
    from app.services.independent_notification_delivery import lock_job_delivery

    async with tenant_session(ctx, maker=sessions) as db:
        run = await db.get_one(ConversationRun, job.job.child_run_id)
        await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-self")
        await transition_run(db, run, "completed")
        await db.commit()

    async with (
        tenant_session(ctx, maker=sessions) as db,
        tenant_session(ctx, maker=sessions) as other,
    ):
        assert await lock_job_delivery(
            db,
            ctx,
            job_id=job.job.id,
            conversation_id=job.job.child_conversation_id,
            run_id=job.job.child_run_id,
        )
        step = (
            sa.select(MoldyStep.id)
            .where(MoldyStep.independent_job_id == job.job.id)
            .with_for_update(nowait=True)
        )
        with pytest.raises(DBAPIError) as locked:
            await other.scalar(step)
        assert getattr(locked.value.orig, "sqlstate", None) == "55P03"
        await other.rollback()
        await db.commit()
        assert await other.scalar(step) == left[0].steps[0].step_id

    from app.async_tasks.results import deliver_result
    from app.models.independent_chat_job import IndependentChatJob
    from app.models.moldy import MoldyDelivery
    from app.services.moldy_tasks import work_detail

    async def deliver():
        async with tenant_session(ctx, maker=sessions) as db:
            source = await db.get_one(IndependentChatJob, job.job.id)
            receipt = await deliver_result(db, source, ctx)
            await db.commit()
            return receipt is not None

    assert sorted(await asyncio.gather(deliver(), deliver())) == [False, True]
    async with tenant_session(ctx, maker=sessions) as db:
        assert len((await db.scalars(sa.select(MoldyDelivery))).all()) == 1
        view = await work_detail(db, ctx, left[0].work_id)
        assert view.summary_state == "waiting" and view.result_refs == [job.job.child_run_id]
        assert view.read_at is None
    from app.conversation_runs.jobs import enqueue_run
    from app.models.conversation_run_input import ConversationRunInput
    from app.services.conversation_run_queue_claim import claim_next_input

    async with tenant_session(ctx, maker=sessions) as db:
        assert await claim_next_input(
            db, conversation_id=job.job.parent_conversation_id, context=ctx
        )
        item = (
            await db.scalars(
                sa.select(ConversationRunInput).where(
                    ConversationRunInput.sender_task_id == job.job.id,
                    ConversationRunInput.source == "subagent_result",
                )
            )
        ).one()
        assert item.run_id and item.execution_request_id
        summary = await db.get_one(ConversationRun, item.run_id)
        assert summary.metadata_json
        assert summary.execution_contract_version == 1 and summary.metadata_json[
            "moldy_result_notice"
        ] == str(item.id)
        await enqueue_run(db, ctx, run_id=summary.id, input_id=item.id)
        await db.commit()
    other = actor(lab, lab.tenant_b).context
    async with tenant_session(other, maker=sessions) as db:
        assert await db.scalar(sa.select(MoldyDelivery.id)) is None


async def test_private_owners_share_100_waiters_with_two_dispatchers(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch
) -> None:
    from app.authz.moldy_turns import next_turns
    from app.config import settings
    from app.database import platform_session
    from app.feature_settings import ASYNC_MAX_OPEN, with_feature
    from app.models import ConversationRun
    from app.models.organization import Organization, Tenant
    from app.services.conversation_run_state import transition_run
    from app.services.moldy_tasks import WaitingTurn, start_task
    from app.services.moldy_turns import dispatch
    from app.tenancy.limit_capacity import active_run_count
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    owners = [actor(lab, lab.tenant_b).context for _ in range(2)]
    seeds = [await _seed_task(lab, sessions, ctx) for ctx in owners]
    with lab.admin.begin() as db:
        db.execute(
            sa.update(Tenant)
            .where(Tenant.id == lab.tenant_b)
            .values(
                limits={"concurrent_run_limit": 2}, settings=with_feature({}, ASYNC_MAX_OPEN, "50")
            )
        )
        db.execute(
            sa.update(Organization)
            .where(Organization.id.in_([ctx.org_id for ctx in owners]))
            .values(settings=with_feature({}, ASYNC_MAX_OPEN, "50"))
        )

    async def queue(ctx, data):
        ids = []
        for _ in range(50):
            async with tenant_session(ctx, maker=sessions) as db:
                view, accepted = await start_task(
                    db, ctx, data.model_copy(update={"request_id": uuid4()})
                )
                assert isinstance(accepted, WaitingTurn)
                assert view.waiting_for == "capacity" and view.steps[0].independent_job_id is None
                ids.append(view.work_id)
                await db.commit()
        return ids

    pending = await asyncio.gather(
        *[queue(ctx, seed) for ctx, seed in zip(owners, seeds, strict=True)]
    )

    async def pick():
        async with platform_session("scheduler.moldy_turns", maker=sessions) as db:
            [selected] = await next_turns(db)
            return selected

    async def claim(ctx, uid):
        async with tenant_session(ctx, maker=sessions) as db:
            job = await dispatch(db, ctx, uid)
            await db.commit()
            return job

    async with tenant_session(owners[0], maker=sessions) as db:
        assert await active_run_count(db, lab.tenant_b) == 0
    assigned = []
    for _ in range(2):
        ctx, uid = await pick()
        assert uid == pending[owners.index(ctx)][0]
        assigned.append(ctx)
        pair = await asyncio.gather(claim(ctx, uid), claim(ctx, uid))
        [accepted] = [one for one in pair if one is not None]
        assert await claim(*await pick()) is None
        async with tenant_session(ctx, maker=sessions) as db:
            assert await active_run_count(db, lab.tenant_b) == 1
            run = await db.get_one(ConversationRun, accepted.job.child_run_id)
            await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-task")
            await transition_run(db, run, "completed")
            await db.commit()
    assert set(assigned) == set(owners)


async def test_private_lease_exchange_is_atomic_and_scoped(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
):
    from datetime import UTC, datetime, timedelta

    from pydantic import SecretStr

    from app.exceptions import AppError
    from app.models.login_session import LoginSession
    from app.models.moldy import MoldyPrivateSession
    from app.services import moldy_private as private

    ctx = actor(lab, lab.tenant_a).context
    other = actor(lab, lab.tenant_a).context
    foreign = actor(lab, lab.tenant_b).context
    sid = uuid4()
    with lab.admin.begin() as db:
        db.execute(
            sa.insert(LoginSession).values(
                id=sid, user_id=ctx.user_id, expires_at=datetime.now(UTC) + timedelta(days=1)
            )
        )
        model = db.scalar(sa.select(Agent.model_id).where(Agent.org_id == ctx.org_id))
    assert model is not None
    token = SecretStr("temporary-resume-reference-" + str(uuid4()))
    async with tenant_session(ctx, maker=sessions) as db:
        opened = await private.start(db, ctx, sid, model, legacy_service())
        current = await private.tab(db, ctx, sid, opened.session_id, SecretStr(opened.lease))
        await private.release(db, current, token)
    for outsider in (other, foreign):
        async with tenant_session(outsider, maker=sessions) as db:
            assert not await db.scalar(
                sa.select(MoldyPrivateSession.id).where(MoldyPrivateSession.id == opened.session_id)
            )

    async def claim():
        async with tenant_session(ctx, maker=sessions) as db:
            try:
                row = await private.tab(db, ctx, sid, opened.session_id, token, resume=True)
                await private.assign(db, row)
                return 200
            except AppError as exc:
                return exc.status

    assert sorted(await asyncio.gather(claim(), claim())) == [200, 404]


async def test_hundred_finished_tasks_return_once_without_displacing_the_question(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch
):
    from app.async_tasks.results import deliver_result
    from app.config import settings
    from app.conversation_gate.ingress import admit
    from app.conversation_gate.policy import current_web_ingress_policy
    from app.conversation_runs.inbox import UserMessage, inbox_gate_value, post_to_inbox
    from app.models import ConversationRun, ConversationRunInput
    from app.models.independent_chat_job import IndependentChatJob
    from app.models.moldy import MoldyDelivery
    from app.services.conversation_run_queue_claim import claim_next_input
    from app.services.conversation_run_state import transition_run
    from app.services.independent_jobs import AcceptedJob
    from app.services.moldy_results import unread_count
    from app.services.moldy_tasks import start_task, work_page
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    ctx = actor(lab, lab.tenant_a).context
    data = await _seed_task(lab, sessions, ctx)
    ids = []
    sources = {}
    for i in range(100):
        async with tenant_session(ctx, maker=sessions) as db:
            _, created = await start_task(db, ctx, data.model_copy(update={"request_id": uuid4()}))
            assert isinstance(created, AcceptedJob)
            ids.append(created.job.id)
            sources[created.job.id] = (created.job.child_conversation_id, created.job.child_run_id)
            await db.commit()
        async with tenant_session(ctx, maker=sessions) as db:
            run = await db.get_one(ConversationRun, created.job.child_run_id)
            await transition_run(db, run, "running", worker_instance_id=f"moldy-eg-e-child-{i}")
            await transition_run(db, run, "completed")
            await db.commit()

    async def send_batch(jobs):
        accepted = 0
        for job in jobs:
            async with tenant_session(ctx, maker=sessions) as db:
                source = await db.get_one(IndependentChatJob, job)
                accepted += int(await deliver_result(db, source, ctx) is not None)
                await db.commit()
        return accepted

    async def question():
        async with tenant_session(ctx, maker=sessions) as db:
            post = UserMessage(
                conversation_id=data.conversation_id,
                context=ctx,
                client_request_id=str(uuid4()),
                input_payload={
                    "messages": [{"role": "user", "content": "질문 497", "id": "question-497"}]
                },
                attachment_ids=[],
            )
            policy = await current_web_ingress_policy(db, ctx.tenant_id)
            _, proof = await admit(policy, *inbox_gate_value(post))
            receipt = await post_to_inbox(db, post, admitted=proof, policy_version=policy.version)
            await db.commit()
            return receipt.queued.id

    first, second, question_id = await asyncio.gather(
        send_batch(ids[::2]), send_batch(ids[1::2] + ids[:10]), question()
    )
    assert first + second == 100
    async with tenant_session(ctx, maker=sessions) as db:
        claimed = await claim_next_input(db, conversation_id=data.conversation_id, context=ctx)
        assert claimed and claimed.input.id == question_id
        assert await db.scalar(sa.select(sa.func.count()).select_from(MoldyDelivery)) == 100
        assert (
            await unread_count(db, ctx, data.main.main_conversation_id, data.main.main_generation)
            == 100
        )
        seen = []
        cursor = None
        for _ in range(5):
            page = await work_page(db, ctx, cursor)
            assert len(page.items) == 20
            seen.extend(item.steps[0].independent_job_id for item in page.items)
            cursor = page.next_cursor
        assert cursor is None and set(seen) == set(ids)
        summaries = (
            await db.scalars(
                sa.select(ConversationRunInput).where(
                    ConversationRunInput.source == "subagent_result",
                    ConversationRunInput.conversation_id == data.conversation_id,
                )
            )
        ).all()
        assert len(summaries) == 100 and all(
            item.status == "pending" and len(str(item.input_payload)) < 1024 for item in summaries
        )

        assert len({item.sender_run_id for item in summaries}) == 100
        assert len({item.delivery_key for item in summaries}) == 100
        assert {
            item.sender_task_id: (item.sender_conversation_id, item.sender_run_id)
            for item in summaries
        } == sources
        assert all(
            item.delivery_key == f"{item.sender_task_id}:{item.sender_run_id}:success"
            for item in summaries
        )
        assert not await db.scalar(
            sa.select(ConversationRunInput.id).where(
                ConversationRunInput.source == "subagent_result",
                ConversationRunInput.conversation_id != data.conversation_id,
                ConversationRunInput.sender_task_id.in_(ids),
            )
        )


async def test_export_omits_active_private_tabs_and_slots(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], tmp_path: Path
) -> None:
    from datetime import UTC, datetime, timedelta
    from zipfile import ZipFile

    from pydantic import SecretStr

    from app.database import platform_session
    from app.models.login_session import LoginSession
    from app.models.moldy import PrivateTextSlot
    from app.schemas.moldy_private import PrivateMessage
    from app.services import moldy_private as private
    from app.services.platform.tenant_export_archive import write_archive

    ctx = actor(lab, lab.tenant_a).context
    sid, slot = uuid4(), uuid4()
    expires = datetime.now(UTC) + timedelta(hours=1)
    with lab.admin.begin() as db:
        db.execute(sa.insert(LoginSession).values(id=sid, user_id=ctx.user_id, expires_at=expires))
        model = db.scalar(sa.select(Agent.model_id).where(Agent.org_id == ctx.org_id))
    assert model is not None
    async with tenant_session(ctx, maker=sessions) as db:
        opened = await private.start(db, ctx, sid, model, legacy_service())
        lease = SecretStr(opened.lease)
        row = await private.tab(db, ctx, sid, opened.session_id, lease)
        data = private.text_for(row)
        data.messages.append(PrivateMessage(role="user", text="private-tab-marker"))
        private.seal(row, data)
        db.add(PrivateTextSlot(id=slot, tenant_id=ctx.tenant_id, expires_at=expires))
        await db.commit()
        assert row.encrypted and row.lease_digest
        omitted = (str(row.id), str(slot), row.encrypted, row.lease_digest, "private-tab-marker")

    path = tmp_path / "with-active-private-tab.zip"
    async with platform_session("tenant_lifecycle.export", maker=sessions) as db:
        assert await db.get(PrivateTextSlot, slot)
        result = await write_archive(db, ctx.tenant_id, path)
    with ZipFile(path) as archive:
        assert result.row_counts["tenants"] == 1
        assert result.row_counts["agents"] > 0
        for name in ("moldy_private_sessions", "private_text_slots"):
            assert result.row_counts[name] == 0
            assert not archive.read(f"tables/{name}.jsonl")
        for entry in archive.namelist():
            payload = archive.read(entry)
            assert not any(item.encode() in payload for item in omitted), entry
    async with tenant_session(ctx, maker=sessions) as db:
        current = await private.tab(db, ctx, sid, opened.session_id, lease)
        assert private.text_for(current).messages == data.messages


async def test_handover_replays_across_two_owner_connections(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    from app.models.moldy import MoldyContext

    ctx = actor(lab, lab.tenant_a).context
    seed = await _seed_task(lab, sessions, ctx)
    after = await _continue_twice(ctx, sessions, seed)
    async with tenant_session(ctx, maker=sessions) as db:
        pairs = await db.execute(
            sa.select(MoldyContext.execution_conversation_id, MoldyContext.active).filter_by(
                main_conversation_id=seed.conversation_id
            )
        )
        rows = pairs.tuples().all()
        assert len(rows) == 2
        assert dict(rows) == {
            seed.conversation_id: False,
            after.execution_conversation_id: True,
        }


async def test_retiring_generation_does_not_wait_on_trigger_or_pause_other_schedules(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    from app.models.agent_trigger import AgentTrigger
    from app.services.moldy_briefings import KEY
    from app.services.moldy_retention import lock_main_profile, pause_owned_briefings

    ctx = actor(lab, lab.tenant_a).context
    seed = await _seed_task(lab, sessions, ctx)
    async with tenant_session(ctx, maker=sessions) as db:
        profile = await lock_main_profile(db, seed.conversation_id, ctx)
        assert profile
        triggers = [
            AgentTrigger(
                tenant_id=ctx.tenant_id,
                org_id=ctx.org_id,
                user_id=ctx.user_id,
                agent_id=profile.agent_id,
                input_message="calendar.read",
                trigger_type="cron",
                schedule_config={
                    KEY: {"profile": str(profile.id), "generation": generation, "revision": 1}
                }
                if generation is not None
                else {"cron_expression": "0 9 * * *"},
            )
            for generation in (0, 0, 1, None)
        ]
        db.add_all(triggers)
        await db.flush()
        ids = [item.id for item in triggers]
        await db.commit()
    async with (
        tenant_session(ctx, maker=sessions) as caller,
        tenant_session(ctx, maker=sessions) as worker,
    ):
        await caller.execute(sa.text("SET LOCAL lock_timeout='30s'"))
        profile = await lock_main_profile(caller, seed.conversation_id, ctx)
        assert profile
        assert await worker.scalar(
            sa.select(AgentTrigger.id).where(AgentTrigger.id == ids[0]).with_for_update()
        )
        assert not await pause_owned_briefings(caller, profile)
        assert set(
            await caller.scalars(sa.select(AgentTrigger.status).where(AgentTrigger.id.in_(ids)))
        ) == {"active"}
        await worker.commit()
        assert await pause_owned_briefings(caller, profile)
        await caller.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        rows = await db.execute(
            sa.select(AgentTrigger.id, AgentTrigger.status).where(AgentTrigger.id.in_(ids))
        )
        assert dict(rows.tuples().all()) == dict(
            zip(ids, ["paused", "paused", "active", "active"], strict=True)
        )


async def test_late_result_claims_only_the_current_main_across_rls_connections(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch
) -> None:
    from app.async_tasks.results import deliver_result
    from app.config import settings
    from app.conversation_runs.jobs import enqueue_run
    from app.models import ConversationRun
    from app.models.conversation_run_input import ConversationRunInput
    from app.models.independent_chat_job import IndependentChatJob
    from app.models.moldy import MoldyDelivery
    from app.schemas.moldy import PreviousExecution
    from app.services.conversation_run_queue_claim import claim_next_input
    from app.services.conversation_run_state import transition_run
    from app.services.independent_jobs import AcceptedJob
    from app.services.moldy_handover import mark_pressure
    from app.services.moldy_tasks import start_task, work_detail
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    ctx = actor(lab, lab.tenant_a).context
    seed = await _seed_task(lab, sessions, ctx)
    async with tenant_session(ctx, maker=sessions) as db:
        view, accepted = await start_task(db, ctx, seed)
        assert isinstance(accepted, AcceptedJob)
        job = accepted.job
        child = await db.get_one(ConversationRun, job.child_run_id)
        await transition_run(db, child, "running", worker_instance_id="moldy-eg-e-handover")
        parent = await db.get_one(ConversationRun, job.parent_run_id)
        await mark_pressure(db, ctx, parent, seed.main)
        await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        result = await start_session(
            db,
            ctx,
            legacy_service(),
            SessionRequest(
                request_id=uuid4(),
                mode="main",
                intent="continue",
                expected_generation=0,
                previous=PreviousExecution(conversation_id=seed.conversation_id, main=seed.main),
            ),
        )
        current = result.execution_conversation_id
        assert current and current != job.parent_conversation_id == seed.conversation_id
        await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        child = await db.get_one(ConversationRun, job.child_run_id)
        await transition_run(db, child, "completed")
        await db.commit()

    async def deliver():
        async with tenant_session(ctx, maker=sessions) as db:
            original = await db.get_one(IndependentChatJob, job.id)
            receipt = await deliver_result(db, original, ctx)
            assert original.parent_conversation_id == seed.conversation_id
            await db.commit()
            return receipt is not None

    assert sorted(await asyncio.wait_for(asyncio.gather(deliver(), deliver()), 25)) == [False, True]
    async with tenant_session(ctx, maker=sessions) as db:
        read = await work_detail(db, ctx, view.work_id)
        assert read.summary_state == "waiting" and read.result_refs == [child.id]
        row = (
            await db.scalars(
                sa.select(ConversationRunInput).filter_by(
                    sender_task_id=job.id, source="subagent_result"
                )
            )
        ).one()
        assert row.conversation_id == current and row.sender_run_id == job.child_run_id
        delivered = (await db.scalars(sa.select(MoldyDelivery).filter_by(receipt=row.id))).one()
        assert delivered.destination_ref == current and delivered.read_at is None
        claimed = await claim_next_input(db, context=ctx, conversation_id=current)
        assert (
            claimed and claimed.input.id == row.id and claimed.run.execution_contract_version == 1
        )
        await enqueue_run(db, ctx, run_id=claimed.run.id, input_id=row.id)
        await db.commit()
    other = actor(lab, lab.tenant_b).context
    async with tenant_session(other, maker=sessions) as db:
        assert await db.get(MoldyDelivery, delivered.id) is None


async def change_main_model(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], ctx: OrgContext
) -> UUID:
    from sqlalchemy import insert

    from app.models import Model
    from app.schemas.moldy import MainContext, PreviousExecution, SessionRequest
    from app.services.moldy_sessions import home, start_session

    alternate = uuid4()
    with lab.admin.begin() as admin:
        admin.execute(
            insert(Model).values(
                id=alternate, provider="openai", model_name="gpt-4o", display_name="Other"
            )
        )
    async with tenant_session(ctx, maker=sessions) as db:
        before = await home(db, ctx, legacy_service())
        assert before.execution_conversation_id and before.model_selection
        prior = PreviousExecution(
            conversation_id=before.execution_conversation_id,
            main=MainContext.model_validate(before, from_attributes=True),
        )
        cmd = SessionRequest(
            request_id=uuid4(),
            mode="main",
            intent="select_model",
            model_id=alternate,
            previous=prior,
            expected_selection=before.model_selection,
            expected_generation=before.main_generation,
        )
        await start_session(db, ctx, legacy_service(), cmd)
    async with tenant_session(ctx, maker=sessions) as db:
        after = await home(db, ctx, legacy_service())
        assert (
            after.models[0].id == alternate
            and after.execution_conversation_id == before.execution_conversation_id
        )
    return alternate


async def _connect_researcher(sessions, ctx, seed):
    from app.models.memory import AgentMemorySettings
    from app.schemas.moldy import DelegationRequest
    from app.services.moldy_delegations import review

    cid = seed.conversation_id
    async with tenant_session(ctx, maker=sessions) as db:
        root = (await db.scalars(sa.select(MoldyProfile.agent_id))).one()
        model = (await db.get_one(Agent, root)).model_id
        target = Agent(
            user_id=ctx.user_id,
            org_id=ctx.org_id,
            tenant_id=ctx.tenant_id,
            name="시장 조사",
            system_prompt="조사",
            model_id=model,
            runtime_policy={"version": 1},
        )
        db.add(target)
        await db.flush()
        target_id = target.id
        db.add(AgentMemorySettings(agent_id=target_id, memory_policy_override="off"))
        await db.commit()
        proposal = DelegationRequest(
            main=seed.main,
            conversation_id=cid,
            target_id=target_id,
            instruction_ref=seed.typed_args.instruction_ref,
            request_id=uuid4(),
            operation="review",
        )
        card = await review(db, ctx, legacy_service(), proposal)
        assert card.action == "link"
        linked = await review(
            db,
            ctx,
            legacy_service(),
            proposal.model_copy(
                update={
                    "operation": "link",
                    "confirmation_id": card.confirmation_id,
                    "request_id": uuid4(),
                }
            ),
        )
        assert linked.action == "next_turn"
        return root, proposal, model


async def test_linked_self_worker_has_only_root_under_rls(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch, tmp_path
):
    from app.authz.conversation_run_scope import (
        RunConversationTarget,
        RunExecutionTarget,
        lock_executable_run,
    )
    from app.authz.independent_job_execution import authorize_independent_job_execution
    from app.config import settings
    from app.dependencies import CurrentUser
    from app.models.agent_lifecycle import ConversationRunAgent
    from app.services.independent_jobs import AcceptedJob
    from app.services.moldy_tasks import start_task
    from app.services.prepared_run_adapter import (
        PreparedRunRequest,
        PreparedRunResolver,
        chat_config_resolver,
    )
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    ctx = actor(lab, lab.tenant_a).context
    seed = await _seed_task(lab, sessions, ctx)
    root, proposal, _ = await _connect_researcher(sessions, ctx, seed)
    assert root != proposal.target_id

    async def submit():
        async with tenant_session(ctx, maker=sessions) as db:
            view, accepted = await start_task(db, ctx, seed)
            await db.commit()
            return view.work_id, accepted

    (left, first), (right, second) = await asyncio.gather(submit(), submit())
    assert left == right and (first is None) != (second is None)
    accepted = first or second
    assert isinstance(accepted, AcceptedJob)
    job = accepted.job
    assert job.parent_agent_id == job.child_agent_id == root
    ctx_user = CurrentUser(id=ctx.user_id, email="owner@test.invalid", name="Owner")
    target = RunExecutionTarget(
        job.child_run_id, RunConversationTarget(job.child_conversation_id, root, ctx)
    )
    async with tenant_session(ctx, maker=sessions) as db:
        assert await authorize_independent_job_execution(
            db, run_id=job.child_run_id, conversation_id=job.child_conversation_id, context=ctx
        )
        run = await lock_executable_run(db, target)
        assert run is not None
        members = (
            await db.execute(
                sa.select(ConversationRunAgent.role, ConversationRunAgent.agent_id_snapshot).where(
                    ConversationRunAgent.run_id == run.id
                )
            )
        ).all()
        assert members == [("root", root)]
        resolver = PreparedRunResolver(
            PreparedRunRequest(ctx, chat_config_resolver(ctx_user, ctx), tmp_path)
        )
        prepared = await resolver(db, run)
        assert prepared.independent_job and not prepared.subagents and not prepared.child_tools
        assert not prepared.child_task_agents
        assert not {t.name for t in prepared.tools} & {
            "task",
            "moldy_platform_read",
            "moldy_propose_work",
        }
        cfg = resolver.execution_cfg
        assert cfg and cfg.access_plan and not cfg.access_plan.sub_agent_links
        assert not cfg.async_subagents and not cfg.subagents_config
        await db.rollback()


@pytest.mark.parametrize("winner", ["cancel", "complete"])
async def test_independent_research_turns_keep_separate_terminal_states(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch, winner: str
):
    from app.config import settings
    from app.exceptions import AppError
    from app.models import ConversationRun, ConversationRunInput
    from app.models.independent_chat_job import IndependentChatJob
    from app.schemas.moldy import DelegationRef, TaskArgs, WorkAction
    from app.services.agent_execution_acceptance import OwnedExecutionRequest, admit_chat_execution
    from app.services.conversation_run_state import transition_run
    from app.services.independent_job_notifications import (
        lock_job_for_terminal,
        project_job_terminal,
    )
    from app.services.independent_jobs import AcceptedJob
    from app.services.moldy_delegations import review
    from app.services.moldy_tasks import apply_action, start_task, work_detail
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    ctx = actor(lab, lab.tenant_a).context
    seed = await _seed_task(lab, sessions, ctx)
    cid = seed.conversation_id
    root, proposal, model = await _connect_researcher(sessions, ctx, seed)
    target_id = proposal.target_id

    async def question(position, text):
        async with tenant_session(ctx, maker=sessions) as db:
            accepted = await admit_chat_execution(
                db,
                OwnedExecutionRequest(
                    conversation_id=cid,
                    root_agent_id=root,
                    context=ctx,
                    source="chat",
                    input_preview=text,
                ),
            )
            run = await db.get_one(ConversationRun, accepted.run_id)
            await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-main")
            db.add(
                ConversationRunInput(
                    conversation_id=cid,
                    user_id=ctx.user_id,
                    agent_id=root,
                    client_request_id=str(uuid4()),
                    source="chat",
                    run_id=run.id,
                    status="claimed",
                    position=position,
                    input_payload={"messages": [{"role": "user", "content": text}]},
                    attachment_ids=[],
                )
            )
            await transition_run(db, run, "completed")
            await db.commit()
            return run.id

    async def delegate(position, text):
        instruction = await question(position, text)
        async with tenant_session(ctx, maker=sessions) as db:
            card = await review(
                db,
                ctx,
                legacy_service(),
                proposal.model_copy(update={"instruction_ref": instruction, "request_id": uuid4()}),
            )
            assert card.action == "delegate" and card.instruction == text
            args = TaskArgs(
                format="text",
                instruction_ref=instruction,
                delegation=DelegationRef(target_id=target_id, confirmation_id=card.confirmation_id),
            )
            view, started = await start_task(
                db, ctx, seed.model_copy(update={"request_id": uuid4(), "typed_args": args})
            )
            assert isinstance(started, AcceptedJob)
            job = started.job
            assert (
                job.parent_conversation_id == cid
                and job.child_agent_id == target_id
                and job.parent_run_id == instruction
            )
            child = await db.get_one(ConversationRun, job.child_run_id)
            await transition_run(db, child, "running", worker_instance_id="moldy-eg-e-research")
            await db.commit()
            return view, job

    first, a = await delegate(2, "국내 공급망을 조사해 주세요.")
    second, b = await delegate(3, "해외 수요를 조사해 주세요.")
    assert (
        a.id != b.id
        and a.child_conversation_id != b.child_conversation_id
        and a.child_run_id != b.child_run_id
    )

    alternate = await change_main_model(lab, sessions, ctx)
    async with tenant_session(ctx, maker=sessions) as db:
        assert (await db.get_one(Agent, root)).model_id == alternate
        researcher = await db.get_one(Agent, target_id)
        assert researcher.model_id == model and researcher.runtime_policy == {"version": 1}
        assert not researcher.model_fallback_list and not researcher.model_params
    last = await question(4, "다음 주 보고서는 목요일에 정리할까요?")
    async with tenant_session(ctx, maker=sessions) as db:
        for view in (first, second):
            assert (await work_detail(db, ctx, view.work_id)).state == "running"

    action = WorkAction(
        action="cancel",
        action_id=uuid4(),
        expected_revision=first.revision,
        step_id=first.steps[0].step_id,
        main=seed.main,
    )
    locked = asyncio.Event()
    waiting = asyncio.Event()

    async def race(op):
        async with tenant_session(ctx, maker=sessions) as db:
            if op != winner:
                await asyncio.wait_for(locked.wait(), 10)
                waiting.set()
            if op == "cancel":
                try:
                    _, stop, fresh = await apply_action(db, ctx, first.work_id, action)
                except AppError as error:
                    assert winner == "complete" and error.status == 409
                    return
                assert winner == "cancel" and fresh and stop == a.child_run_id
            else:
                job = await lock_job_for_terminal(db, a.child_run_id)
                assert job and job.id == a.id
                child = await db.get_one(ConversationRun, a.child_run_id, with_for_update=True)
                if winner == "cancel":
                    assert child.status == "canceling"
                    await transition_run(
                        db, child, "canceled", cancellation_ack_worker_id="moldy-eg-e-research"
                    )
                else:
                    await transition_run(db, child, "completed")
            if op == winner:
                locked.set()
                await asyncio.wait_for(waiting.wait(), 10)
            await db.commit()

    await asyncio.gather(race("cancel"), race("complete"))
    expected = "canceled" if winner == "cancel" else "completed"
    async with tenant_session(ctx, maker=sessions) as db:
        assert (await work_detail(db, ctx, first.work_id)).state == expected
        assert (await work_detail(db, ctx, second.work_id)).state == "running"
        child = await db.get_one(ConversationRun, b.child_run_id, with_for_update=True)
        await transition_run(db, child, "completed")
        await db.commit()
    async with tenant_session(ctx, maker=sessions) as db:
        for job, view, state in ((a, first, expected), (b, second, "completed")):
            current = await db.get_one(ConversationRun, job.child_run_id, with_for_update=True)
            assert current.status == state
            with pytest.raises(ValueError, match="Invalid run status transition"):
                await transition_run(db, current, "running")
            await project_job_terminal(db, ConversationRun(id=current.id, status="interrupted"))
            detail = await work_detail(db, ctx, view.work_id)
            assert (
                detail.state == detail.steps[0].state == state
                and "cancel" not in detail.allowed_actions
            )
            stored = await db.get_one(IndependentChatJob, job.id)
            assert (stored.cancel_requested_at is not None) == (state == "canceled")
        assert (await db.get_one(ConversationRun, last)).status == "completed"


async def _continue_twice(ctx, sessions, seed):
    from app.models import ConversationRun
    from app.schemas.moldy import PreviousExecution

    async with tenant_session(ctx, maker=sessions) as db:
        row = (
            await db.scalars(
                sa.select(ConversationRun).filter_by(conversation_id=seed.conversation_id)
            )
        ).one()
        row.metadata_json = {**(row.metadata_json or {}), "moldy_context_policy": "retired"}
        await db.commit()
    data = SessionRequest(
        request_id=uuid4(),
        mode="main",
        intent="continue",
        expected_generation=0,
        previous=PreviousExecution(conversation_id=seed.conversation_id, main=seed.main),
    )

    async def rotate():
        async with tenant_session(ctx, maker=sessions) as db:
            return await start_session(db, ctx, legacy_service(), data)

    before, after = await asyncio.wait_for(asyncio.gather(rotate(), rotate()), timeout=25)
    assert before == after and after.context_revision == 2
    assert after.main_conversation_id == seed.conversation_id != after.execution_conversation_id
    return after


async def test_successor_waiting_task_dispatches_once_under_rls(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch
) -> None:
    from app.async_tasks import slots
    from app.config import settings
    from app.conversation_runs.jobs import enqueue_run
    from app.models.independent_chat_job import IndependentChatJob
    from app.models.organization import Tenant
    from app.services.moldy_tasks import WaitingTurn, start_task
    from app.services.moldy_turns import dispatch
    from app.tenancy.limit_capacity import active_run_count
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    ctx = actor(lab, lab.tenant_a).context
    other = actor(lab, lab.tenant_a).context
    seed = await _seed_task(lab, sessions, ctx)
    async with tenant_session(ctx, maker=sessions) as db:
        occupied = await active_run_count(db, ctx.tenant_id)
    with lab.admin.begin() as admin:
        saved = admin.scalar(sa.select(Tenant.limits).where(Tenant.id == ctx.tenant_id))
        admin.execute(
            sa.update(Tenant)
            .where(Tenant.id == ctx.tenant_id)
            .values(limits={"concurrent_run_limit": occupied + 2})
        )
    try:
        after = await _continue_twice(ctx, sessions, seed)
        data = await _question_for_task(sessions, ctx, after)
        async with tenant_session(ctx, maker=sessions) as db:
            view, waiting = await start_task(db, ctx, data)
            assert isinstance(waiting, WaitingTurn)
            await db.commit()
            assert (await start_task(db, ctx, data)) == (view, None)
        async with tenant_session(other, maker=sessions) as db:
            assert await dispatch(db, other, view.work_id) is None

        async def assign():
            async with tenant_session(ctx, maker=sessions) as db:
                accepted = await dispatch(db, ctx, view.work_id)
                if accepted:
                    await enqueue_run(
                        db, ctx, run_id=accepted.job.child_run_id, input_id=accepted.input_id
                    )
                await db.commit()
                return accepted

        assigned = await asyncio.wait_for(asyncio.gather(assign(), assign()), timeout=30)
        (winner,) = [job for job in assigned if job]
        assert winner.input_id
        async with tenant_session(ctx, maker=sessions) as db:
            job = (
                await db.scalars(
                    sa.select(IndependentChatJob).filter_by(
                        parent_conversation_id=after.execution_conversation_id
                    )
                )
            ).one()
            assert job.id == winner.job.id
            assert (
                await slots.parent_of_run(db, ctx, job.child_run_id)
                == after.execution_conversation_id
            )
            assert await slots.turn_taken_at(db, ctx, job.child_run_id) is not None
            assert job.parent_run_id == data.typed_args.instruction_ref
            assert not await db.scalar(
                sa.select(IndependentChatJob.id).filter_by(
                    parent_conversation_id=seed.conversation_id
                )
            )
    finally:
        with lab.admin.begin() as admin:
            admin.execute(sa.update(Tenant).where(Tenant.id == ctx.tenant_id).values(limits=saved))


async def test_deadline_without_a_parent_delivery_survives_concurrent_sweeps(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from app.async_tasks import results
    from app.config import settings
    from app.models import ConversationRun
    from app.models.independent_chat_job import IndependentChatJob
    from app.services.conversation_run_state import transition_run
    from app.services.independent_jobs import AcceptedJob
    from app.services.moldy_tasks import start_task
    from tests.feature_setting_helpers import company_allows_independent_work

    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    monkeypatch.setattr(results, "async_session", sessions)
    monkeypatch.setattr(results, "_scan_after", None)
    ctx = actor(lab, lab.tenant_a).context
    data = await _seed_task(lab, sessions, ctx)
    async with tenant_session(ctx, maker=sessions) as db:
        _, started = await start_task(db, ctx, data)
        assert isinstance(started, AcceptedJob)
        job_id, run_id = started.job.id, started.job.child_run_id
        run = await db.get_one(ConversationRun, run_id)
        await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-expired")
        run.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=31)
        await db.commit()
    await asyncio.gather(results.recover_task_results(), results.recover_task_results())
    async with tenant_session(ctx, maker=sessions) as db:
        job = await db.get_one(IndependentChatJob, job_id)
        run = await db.get_one(ConversationRun, run_id)
        assert job.timed_out_at and run.cancel_requested_at and run.status == "canceling"
        assert job.result_delivered_run_id is None
        stopped = job.timed_out_at, run.cancel_requested_at
    await results.recover_task_results()
    async with tenant_session(ctx, maker=sessions) as db:
        job = await db.get_one(IndependentChatJob, job_id)
        run = await db.get_one(ConversationRun, run_id)
        assert (job.timed_out_at, run.cancel_requested_at) == stopped


async def test_recipient_confirmations_serialize_on_the_same_pair(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession], monkeypatch
) -> None:
    from types import SimpleNamespace

    from app.exceptions import AppError
    from app.models.independent_chat_job import IndependentChatJob
    from app.models.moldy import MoldyConfirmation, MoldyRequest
    from app.models.skill import AgentSkillLink, Skill
    from app.schemas.moldy import LinkRecipient, LinkRequest
    from app.services.moldy_links import change_link
    from app.skills.intake import evidence

    ctx = actor(lab, lab.tenant_a).context
    seed = await _seed_task(lab, sessions, ctx)
    scope = {"user_id": ctx.user_id, "tenant_id": ctx.tenant_id, "org_id": ctx.org_id}
    async with tenant_session(ctx, maker=sessions) as db:
        root = await db.scalar(
            sa.select(MoldyProfile.agent_id).where(
                MoldyProfile.main_conversation_id == seed.main.main_conversation_id
            )
        )
        assert root
        target = Agent(
            **scope,
            model_id=(await db.get_one(Agent, root)).model_id,
            name="기술 리서처",
            system_prompt="조사",
            runtime_policy={"version": 1},
        )
        skill = Skill(**scope, name="보고서 작성", slug="report-" + uuid4().hex)
        db.add_all([target, skill])
        await db.flush()
        target_id, skill_id = target.id, skill.id
        data = LinkRequest(
            main=seed.main,
            conversation_id=seed.conversation_id,
            operation="review",
            request_id=uuid4(),
            recipient=LinkRecipient(id=target_id, revision=target.updated_at.isoformat()),
            target_id=skill_id,
            revision=skill.updated_at.isoformat(),
            kind="skill",
        )
        await db.commit()

    async def inspected(db, context, item, **options):
        assert context == ctx and item.id == skill_id
        return SimpleNamespace(plan=lambda: {"inspection": "moldy-eg-e-fixed"})

    monkeypatch.setattr(evidence, "verify", inspected)
    async with tenant_session(ctx, maker=sessions) as db:
        card = await change_link(db, ctx, legacy_service(), data)
        assert card.state == "connect"
        assert not await db.scalar(
            sa.select(AgentSkillLink).where(AgentSkillLink.agent_id == target_id)
        )
    request = data.model_copy(
        update={
            "operation": "confirm",
            "confirmation_id": card.confirmation_id,
            "request_id": uuid4(),
        }
    )

    async def decide(cmd):
        async with tenant_session(ctx, maker=sessions) as db:
            return await change_link(db, ctx, legacy_service(), cmd)

    first, second = await asyncio.gather(decide(request), decide(request))
    assert first == second and first.state == "connected"
    with pytest.raises(AppError) as blocked:
        await decide(request.model_copy(update={"request_id": uuid4(), "operation": "reject"}))
    assert blocked.value.status == 409
    async with tenant_session(ctx, maker=sessions) as db:
        assert (
            await db.scalars(
                sa.select(AgentSkillLink.agent_id).where(AgentSkillLink.skill_id == skill_id)
            )
        ).all() == [target_id]
        assert (
            await db.scalars(
                sa.select(MoldyRequest.target_id).where(
                    MoldyRequest.request_id == request.request_id
                )
            )
        ).one() == card.confirmation_id
        assert (await db.get_one(MoldyConfirmation, card.confirmation_id)).decision == "connect"
        assert not await db.scalar(
            sa.select(IndependentChatJob).where(IndependentChatJob.child_agent_id == target_id)
        )
