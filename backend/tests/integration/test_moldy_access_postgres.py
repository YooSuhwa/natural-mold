import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from itertools import count
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.agent_runtime.moldy_platform import Boundary
from app.approvals.moldy_access import DRAFT
from app.authz.runtime import legacy_service
from app.chat_recovery.fence import RunFence
from app.conversation_gate.policy import read_private_text_policy
from app.database import tenant_session
from app.exceptions import AppError, ConflictError
from app.models import Agent, Conversation, ConversationRun, ConversationRunInput
from app.models.audit_event import AuditEvent
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.login_session import LoginSession
from app.models.moldy import MoldyContext, MoldyRequest, MoldySummary
from app.models.moldy_access import AccessPreference, AccessSession, PrivateDraft
from app.models.organization import Tenant
from app.schemas.moldy import AccessPreviewRequest, AccessUpdate
from app.services import moldy_access, moldy_drafts, moldy_sessions
from app.services.moldy_access_run import KEY, live
from app.services.moldy_context import pin_unasked_run
from app.services.moldy_history import boundary_summary, reconcile, recorded
from app.services.moldy_turn_skills import TURN_KEYS, earlier_turns
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import actor
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.test_moldy_marker import _seed_task
from tests.test_moldy_history import frame


async def test_contested_preview_and_revocation_across_fresh_workers(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    ctx = actor(lab, lab.tenant_a).context
    with lab.admin.begin() as db:
        db.execute(
            sa.update(Tenant)
            .where(Tenant.id == ctx.tenant_id)
            .values(
                settings={
                    "guardrails": {
                        "mode": "open",
                        "tool_risk": {"write_internal": "approval_relaxable"},
                    }
                }
            )
        )
    task = await _seed_task(lab, sessions, ctx)
    login = uuid4()
    with lab.admin.begin() as db:
        db.execute(
            sa.insert(LoginSession).values(
                id=login,
                user_id=ctx.user_id,
                expires_at=datetime.now(UTC) + timedelta(hours=2),
            )
        )
    authz = legacy_service()
    async with tenant_session(ctx, maker=sessions) as db:
        original = await moldy_sessions.home(db, ctx, authz, login)
        assert original.access and original.access.options["full"].enabled
        scope = AccessPreviewRequest(
            main=task.main,
            conversation_id=task.conversation_id,
            expected_revision=original.access.revision,
            action_ids=[DRAFT],
        )
        preview = await moldy_access.preview(db, ctx, authz, login, scope)
    confirm = AccessUpdate(
        main=task.main,
        conversation_id=task.conversation_id,
        expected_revision=preview.revision,
        request_id=uuid4(),
        mode="full",
        preview_id=preview.preview_id,
        action_ids=[DRAFT],
    )
    barrier = asyncio.Barrier(2)
    workers: set[int] = set()

    async def attempt(command: AccessUpdate) -> str:
        async with tenant_session(ctx, maker=sessions) as db:
            pid = await db.scalar(sa.select(sa.func.pg_backend_pid()))
            assert isinstance(pid, int)
            workers.add(pid)
            await barrier.wait()
            try:
                return (await moldy_access.change(db, ctx, authz, login, command)).access.effective
            except ConflictError as exc:
                await db.rollback()
                return exc.code

    async with asyncio.timeout(30):
        results = await asyncio.gather(
            attempt(confirm),
            attempt(confirm.model_copy(update={"request_id": uuid4()})),
        )
    assert len(workers) == 2
    assert sorted(results) == ["ACCESS_CHANGED", "full"]
    async with tenant_session(ctx, maker=sessions) as db:
        rows = (
            await db.scalars(sa.select(AccessSession).where(AccessSession.login_id == login))
        ).all()
        assert len(rows) == 1 and rows[0].confirmed_at and not rows[0].revoked_at
        request = (
            await db.scalars(
                sa.select(MoldyRequest).where(
                    MoldyRequest.user_id == ctx.user_id,
                    MoldyRequest.operation == "access",
                )
            )
        ).one()
        winner = confirm.model_copy(update={"request_id": request.request_id})
        receipt = await moldy_access.change(db, ctx, authz, login, winner)
        assert receipt.access.expires_at == rows[0].expires_at
    async with tenant_session(ctx, maker=sessions) as db:
        downgrade = AccessUpdate(
            main=task.main,
            conversation_id=task.conversation_id,
            expected_revision=receipt.access.revision,
            request_id=uuid4(),
            mode="read_only",
        )
        reduced = await moldy_access.change(db, ctx, authz, login, downgrade)
        assert reduced.access.effective == "read_only"
    async with tenant_session(ctx, maker=sessions) as db:
        late = await moldy_access.change(db, ctx, authz, login, winner)
        assert late.access.effective == "read_only"
        assert late.access.expires_at is None
        row = (
            await db.scalars(sa.select(AccessSession).where(AccessSession.login_id == login))
        ).one()
        assert row.revoked_at
        pref = await db.get_one(AccessPreference, row.preference_id, with_for_update=True)
        with pytest.raises(ConflictError, match="읽기 전용"):
            await moldy_drafts.store_locked(db, ctx, pref, uuid4(), "철회 후의 변경")
        assert not await db.scalar(
            sa.select(PrivateDraft.id).where(PrivateDraft.preference_id == pref.id)
        )


async def test_lost_copy_reply_same_command_has_one_receipt_no_cross_company_lookup(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    ctx = actor(lab, lab.tenant_a).context
    other = actor(lab, lab.tenant_b).context
    peer = actor(lab, lab.tenant_a).context
    await _seed_task(lab, sessions, ctx)
    command = uuid4()
    barrier = asyncio.Barrier(2)
    workers: set[int] = set()

    async def persist(text: str, *, race: bool = False) -> UUID:
        async with tenant_session(ctx, maker=sessions) as db:
            if race:
                pid = await db.scalar(sa.select(sa.func.pg_backend_pid()))
                assert isinstance(pid, int)
                workers.add(pid)
                await barrier.wait()
            row = (
                await db.scalars(
                    sa.select(AccessPreference)
                    .where(AccessPreference.user_id == ctx.user_id)
                    .with_for_update()
                )
            ).one()
            result = await moldy_drafts.store_locked(db, ctx, row, command, text)
            await db.commit()
            return result

    text = "일요일 모임에 책 한 권을 준비해 주세요."
    async with asyncio.timeout(30):
        await asyncio.gather(persist(text, race=True), persist(text, race=True))
    assert len(workers) == 2
    recovered = await persist(text)
    with pytest.raises(ConflictError) as mismatch:
        await persist("변경된 내용")
    assert mismatch.value.code == "MOLDY_REQUEST_CONFLICT"
    async with tenant_session(ctx, maker=sessions) as db:
        saved = (
            await db.scalars(sa.select(PrivateDraft).where(PrivateDraft.command_id == command))
        ).one()
        assert recovered == saved.id and text not in saved.encrypted
        assert (await moldy_drafts.open_draft(db, ctx, legacy_service(), recovered)).text == text
    with lab.admin.begin() as db:
        assert (
            db.scalar(
                sa.select(sa.func.count())
                .select_from(AuditEvent)
                .where(
                    AuditEvent.action == "moldy.draft_saved",
                    AuditEvent.actor_user_id == ctx.user_id,
                )
            )
            == 1
        )
    for outsider in (peer, other):
        async with tenant_session(outsider, maker=sessions) as db:
            with pytest.raises(AppError) as denied:
                await moldy_drafts.open_draft(db, outsider, legacy_service(), recovered)
            assert denied.value.status == 404
            assert text not in denied.value.message
            if outsider == other:
                assert await db.get(PrivateDraft, recovered) is None


async def test_earlier_questions_are_found_by_what_their_runs_recorded(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    owner, other = actor(lab, lab.tenant_a), actor(lab, lab.tenant_a)
    ctx = owner.context
    minutes = count()
    quoted = '질문 "둘"'

    def ran(meta: dict | None, *, source: str = "CHAT", where=owner, agent: UUID | None = None):
        run = uuid4()
        scope = where.context
        with lab.admin.begin() as db:
            chat = db.execute(
                sa.select(Conversation).where(Conversation.id == where.conversation)
            ).one()
            db.execute(
                sa.insert(ConversationRun).values(
                    id=run,
                    tenant_id=scope.tenant_id,
                    org_id=scope.org_id,
                    user_id=scope.user_id,
                    conversation_id=where.conversation,
                    agent_id=agent or chat.agent_id,
                    source="chat",
                    run_source=source,
                    status="completed",
                    created_at=datetime(2026, 12, 1) + timedelta(minutes=next(minutes)),
                    metadata_json=meta,
                )
            )
        return run

    edited = {"moldy_fork_question": "one", "moldy_selection_input": "before the edit"}
    chosen = {
        "moldy_fork_question": None,
        "moldy_selection_input": quoted,
        "moldy_turn_instructions": {"skill": "버전"},
    }
    referred = {"moldy_turn_references": {"input_id": "three", "origin_id": "run", "digest": "d"}}
    asked = {"moldy_selection_input": "four"}
    for meta in (edited, chosen, referred):
        ran(meta)
    for meta in (None, {}, asked, {"moldy_selection_input": ["one"]}):
        ran(meta)
    for value in ("three", ["three"], {"input_id": None}, None):
        ran({"moldy_turn_references": value})
    ran(edited, source="GOAL")
    ran(edited, where=other)
    with lab.admin.begin() as db:
        agent = uuid4()
        columns = [c for c in Agent.__table__.c if c.name not in ("id", "runtime_name")]
        kept = db.execute(sa.select(*columns).where(Agent.org_id == ctx.org_id)).mappings().one()
        db.execute(sa.insert(Agent).values(**kept, id=agent, runtime_name=agent.hex))
    ran(edited, agent=agent)
    fence = RunFence(ran(edited), "worker", 1, uuid4(), ctx, owner.conversation)

    async with tenant_session(ctx, maker=sessions) as db:
        found = await earlier_turns(db, fence, ("one", quoted, "three"))
        assert found == [
            {key: meta.get(key) for key in TURN_KEYS} for meta in (edited, chosen, referred)
        ]
        assert await earlier_turns(db, fence, ("before the edit",)) == found[:1]
        assert not await earlier_turns(db, fence, ("",))
    async with tenant_session(other.context, maker=sessions) as db:
        assert not await earlier_turns(db, replace(fence, tenant=other.context), ("one",))


async def test_a_recorded_excerpt_is_found_again_by_its_owner_only(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    ctx = actor(lab, lab.tenant_a).context
    peer = replace(actor(lab, lab.tenant_a).context, org_id=ctx.org_id)
    await _seed_task(lab, sessions, ctx)
    rows = [frame(number, f"토론 주제 {number}") for number in range(8)]
    older, latest = Boundary(2, ("0", "1")), Boundary(4, ("3", "1", "2"))
    async with tenant_session(ctx, maker=sessions) as db:
        main = (await db.scalars(sa.select(MoldyContext).where(MoldyContext.active))).one()
        main.context_revision = 12
        chat = main.execution_conversation_id
        policy = (await read_private_text_policy(db, ctx.tenant_id)).version
        await reconcile(db, ctx, main, rows, policy)
        for boundary in (older, latest):
            await boundary_summary(db, ctx, main, rows, policy, boundary)
        await db.commit()

    async def found(boundary: Boundary, reader=ctx) -> bool:
        async with tenant_session(reader, maker=sessions) as db:
            return await recorded(db, reader, chat, boundary)

    assert await found(latest)
    assert not await found(older)
    assert not await found(latest, peer)
    for version in (1, None):
        with lab.admin.begin() as db:
            db.execute(
                sa.update(MoldySummary)
                .where(MoldySummary.context_id == main.id, MoldySummary.status == "ready")
                .values(payload={"version": version, "topic_refs": [], "cutoff": 4})
            )
        assert not await found(latest)


async def test_a_run_that_nobody_asked_for_keeps_the_access_it_goes_on_under(
    lab: RlsLab, sessions: async_sessionmaker[AsyncSession]
) -> None:
    ctx, peer = (actor(lab, lab.tenant_a).context for _ in range(2))
    await _seed_task(lab, sessions, ctx)
    moments = count(1)
    async with tenant_session(ctx, maker=sessions) as db:
        chat = (await db.scalars(sa.select(MoldyContext).where(MoldyContext.active))).one()
        chat = chat.execution_conversation_id
        asked = (
            await db.scalars(
                sa.select(ConversationRun).where(ConversationRun.conversation_id == chat)
            )
        ).one()
        pref = (await db.scalars(sa.select(AccessPreference))).one()

    def pinned(mode: str) -> dict:
        return {KEY: {"preference": str(pref.id), "epoch": pref.read_epoch, "mode": mode}}

    def ran(meta: dict | None = None) -> UUID:
        run = uuid4()
        with lab.admin.begin() as db:
            db.execute(
                sa.insert(ConversationRun).values(
                    id=run,
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    user_id=ctx.user_id,
                    conversation_id=chat,
                    agent_id=asked.agent_id,
                    source="chat",
                    run_source="CHAT",
                    status="completed",
                    created_at=asked.created_at + timedelta(minutes=next(moments)),
                    execution_contract_version=1 if meta else None,
                    metadata_json=meta,
                )
            )
        return run

    def written_to(run: UUID) -> UUID:
        left = ran()
        queued, number = uuid4(), next(moments)
        with lab.admin.begin() as db:
            db.execute(
                sa.insert(ConversationRunInput).values(
                    id=queued,
                    conversation_id=chat,
                    user_id=ctx.user_id,
                    agent_id=asked.agent_id,
                    client_request_id=str(uuid4()),
                    source="steer",
                    run_id=left,
                    status="claimed",
                    position=number,
                    input_payload={},
                )
            )
            db.execute(
                sa.insert(ConversationRunSteer).values(
                    id=uuid4(),
                    tenant_id=ctx.tenant_id,
                    org_id=ctx.org_id,
                    user_id=ctx.user_id,
                    conversation_id=chat,
                    run_id=run,
                    client_request_id=uuid4(),
                    sequence=number,
                    text="추가 조사",
                    status="queued",
                    queued_input_id=queued,
                )
            )
        return left

    async def mode_of(run: UUID, reader=ctx) -> str | None:
        async with tenant_session(reader, maker=sessions) as db:
            await pin_unasked_run(db, reader, run)
            await db.commit()
        async with tenant_session(ctx, maker=sessions) as db:
            row = await db.get_one(ConversationRun, run)
            return (await live(db, ctx, row)).mode if row.metadata_json else None

    question = ran(pinned("read_only"))
    newer = ran(pinned("standard"))
    assert await mode_of(written_to(question)) == "read_only"
    assert await mode_of(written_to(newer)) == await mode_of(ran()) == "standard"
    ran(pinned("read_only"))
    ran({**pinned("standard"), "moldy_result_notice": str(uuid4())})
    assert await mode_of(ran()) == "read_only"
    assert await mode_of(ran(), peer) is None
