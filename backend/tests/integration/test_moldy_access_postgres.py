import asyncio
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.approvals.moldy_access import DRAFT
from app.authz.runtime import legacy_service
from app.database import tenant_session
from app.exceptions import AppError, ConflictError
from app.models.audit_event import AuditEvent
from app.models.login_session import LoginSession
from app.models.moldy import MoldyRequest
from app.models.moldy_access import AccessPreference, AccessSession, PrivateDraft
from app.models.organization import Tenant
from app.schemas.moldy import AccessPreviewRequest, AccessUpdate
from app.services import moldy_access, moldy_drafts, moldy_sessions
from tests.authz.i06_rls_lab import RlsLab
from tests.authz.test_ag_ui_command_receipt_integration import actor
from tests.authz.test_ag_ui_command_receipt_integration import lab as lab
from tests.authz.test_ag_ui_command_receipt_integration import sessions as sessions
from tests.integration.test_moldy_marker import _seed_task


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
