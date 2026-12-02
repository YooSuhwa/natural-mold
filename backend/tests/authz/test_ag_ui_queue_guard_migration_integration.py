"""Upgrade both deployed i51 catalogs without disturbing persisted chat requests."""

import asyncio
from collections.abc import AsyncIterator, Iterator
from uuid import UUID, uuid4

import pytest
import sqlalchemy as sa
from alembic.config import Config
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from alembic import command
from app.config import settings
from app.database import tenant_session
from app.models import Conversation, ConversationRun
from app.models.conversation_run import utc_now_naive
from tests.authz.i06_rls_lab import BACKEND, RlsLab, async_url, rls_lab
from tests.authz.test_ag_ui_command_receipt_integration import Actor, actor

pytestmark = [pytest.mark.integration, pytest.mark.asyncio]
_I39 = "i39_skill_approval_default"
_I51 = "i51_ag_ui_commands"
_I52 = "i52_ag_ui_queue_claim_guard"
_PUBLIC = "keep-this-run-id"
_DIGEST = "7" * 64
_SELECTED = "previously-selected-checkpoint"
_REFUSAL = "Cannot downgrade while selected AG-UI inputs need a queue claim guard"


@pytest.fixture
def lab() -> Iterator[RlsLab]:
    with rls_lab() as disposable:
        yield disposable


@pytest.fixture
def config(lab: RlsLab, monkeypatch: pytest.MonkeyPatch) -> Config:
    monkeypatch.setattr(settings, "db_rls_enabled", True)
    monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
    monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
    config = Config(str(BACKEND / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND / "alembic"))
    config.attributes["database_url"] = async_url(lab.admin_url)
    return config


@pytest.fixture
async def sessions(lab: RlsLab) -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine(async_url(lab.app_url))
    try:
        yield async_sessionmaker(engine, expire_on_commit=False)
    finally:
        await engine.dispose()


def assert_catalog(lab: RlsLab, revision: str, *, guard: bool) -> None:
    with lab.admin.connect() as db:
        assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == revision
        assert db.scalar(sa.text("SELECT to_regclass('ag_ui_command_receipts') IS NOT NULL"))
        assert (
            db.scalar(
                sa.text("SELECT to_regprocedure('moldy_guard_ag_ui_queue_claim()') IS NOT NULL")
            )
            is guard
        )
        count = db.scalar(
            sa.text(
                "SELECT count(*) FROM pg_trigger t JOIN pg_proc p ON p.oid = t.tgfoid "
                "WHERE t.tgrelid = 'conversation_run_inputs'::regclass "
                "AND t.tgname = 'ck_ag_ui_selected_queue_claim' AND NOT t.tgisinternal "
                "AND t.tgenabled = 'O' AND p.proname = 'moldy_guard_ag_ui_queue_claim' "
                "AND NOT p.prosecdef"
            )
        )
        assert count == int(guard)


async def deployed_table(db: AsyncSession, name: str) -> sa.Table:
    # A historical writer must only use columns present in the deployed catalog.
    connection = await db.connection()
    return await connection.run_sync(
        lambda conn: sa.Table(name, sa.MetaData(), autoload_with=conn, resolve_fks=False)
    )


async def persist_input(db: AsyncSession, owner: Actor, *, selected: bool) -> UUID:
    # The i51 writer did not know current account or feature-setting columns.
    # Insert the deployed queue and receipt shape under the ordinary application role.
    agent_id = await db.scalar(
        sa.select(Conversation.agent_id).where(Conversation.id == owner.conversation)
    )
    assert agent_id is not None
    input_id = uuid4()
    queue = await deployed_table(db, "conversation_run_inputs")
    now = utc_now_naive()
    await db.execute(
        queue.insert().values(
            id=input_id,
            conversation_id=owner.conversation,
            agent_id=agent_id,
            user_id=owner.context.user_id,
            client_request_id=str(uuid4()),
            source="chat",
            position=1,
            status="pending",
            priority=0,
            revision=1,
            attachment_ids=[],
            created_at=now,
            updated_at=now,
            input_payload={"messages": [{"role": "user", "content": "hello"}]},
        )
    )
    receipts = await deployed_table(db, "ag_ui_command_receipts")
    await db.execute(
        receipts.insert().values(
            input_id=input_id,
            conversation_id=owner.conversation,
            user_id=owner.context.user_id,
            org_id=owner.context.org_id,
            tenant_id=owner.context.tenant_id,
            public_run_id=_PUBLIC,
            request_digest=_DIGEST,
            projection_version="1",
            created_at=now,
        )
    )
    if selected:
        await db.execute(
            sa.update(Conversation)
            .where(Conversation.id == owner.conversation)
            .values(active_branch_checkpoint_id=_SELECTED)
        )
    await db.commit()
    return input_id


async def assert_retained(db: AsyncSession, owner: Actor, input_id: UUID, status: str) -> None:
    checkpoint = await db.scalar(
        sa.select(Conversation.active_branch_checkpoint_id).where(
            Conversation.id == owner.conversation
        )
    )
    assert checkpoint == _SELECTED
    receipts = await deployed_table(db, "ag_ui_command_receipts")
    receipt = (
        await db.execute(
            sa.select(receipts).where(
                receipts.c.conversation_id == owner.conversation,
                receipts.c.public_run_id == _PUBLIC,
            )
        )
    ).one()
    assert (receipt.input_id, receipt.request_digest) == (input_id, _DIGEST)
    assert receipt.run_id is None and receipt.projection_version == "1"
    queue = await deployed_table(db, "conversation_run_inputs")
    input_row = (await db.execute(sa.select(queue).where(queue.c.id == input_id))).one()
    assert (input_row.status, input_row.run_id, input_row.checkpoint_id) == (
        status,
        None,
        None,
    )
    assert input_row.input_payload == {"messages": [{"role": "user", "content": "hello"}]}
    assert not await db.scalar(
        sa.select(ConversationRun.id).where(ConversationRun.conversation_id == owner.conversation)
    )


async def saved_rows(db: AsyncSession, owner: Actor) -> list[dict[str, object]]:
    # Each table must have exactly the original row; include all columns in the comparison.
    result = []
    for name, key in (
        ("conversations", "id"),
        ("conversation_run_inputs", "conversation_id"),
        ("conversation_runs", "conversation_id"),
        ("ag_ui_command_receipts", "conversation_id"),
    ):
        table = await deployed_table(db, name)
        row = (
            (await db.execute(sa.select(table).where(table.c[key] == owner.conversation)))
            .mappings()
            .one()
        )
        result.append(dict(row))
    return result


async def claim_without_pin(
    db: AsyncSession, owner: Actor, input_id: UUID, *, attested_default: bool = False
) -> UUID:
    queue = await deployed_table(db, "conversation_run_inputs")
    queued = (await db.execute(sa.select(queue).where(queue.c.id == input_id))).one()
    run = ConversationRun(
        id=uuid4(),
        conversation_id=owner.conversation,
        agent_id=queued.agent_id,
        user_id=owner.context.user_id,
        tenant_id=owner.context.tenant_id,
        org_id=owner.context.org_id,
        source="chat",
        status="queued",
        is_active=True,
        metadata_json={
            "queue_input_id": str(queued.id),
            "client_request_id": queued.client_request_id,
            "checkpoint_id": None,
            **({"ag_ui_default_branch_at_claim": True} if attested_default else {}),
        },
    )
    db.add(run)
    await db.flush()
    now = utc_now_naive()
    await db.execute(
        queue.update()
        .where(queue.c.id == input_id)
        .values(
            status="claimed",
            run_id=run.id,
            claimed_at=now,
            updated_at=now,
            revision=queued.revision + 1,
        )
    )
    await db.commit()
    return run.id


@pytest.mark.parametrize("provisional", [False, True], ids=["original-i51", "guarded-i51"])
async def test_upgrade_keeps_selected_pending_receipt(
    lab: RlsLab, config: Config, sessions: async_sessionmaker[AsyncSession], provisional: bool
) -> None:
    owner = actor(lab, lab.tenant_a)
    await asyncio.to_thread(command.downgrade, config, _I39)
    await asyncio.to_thread(command.upgrade, config, _I51)
    assert_catalog(lab, _I51, guard=False)
    if provisional:
        # The provisional schema had the same live guard but its stamp still pointed at i51.
        await asyncio.to_thread(command.upgrade, config, _I52)
        await asyncio.to_thread(command.stamp, config, _I51)
    assert_catalog(lab, _I51, guard=provisional)
    async with tenant_session(owner.context, maker=sessions) as db:
        assert await db.scalar(
            sa.text(
                "SELECT NOT (rolsuper OR rolbypassrls) FROM pg_roles WHERE rolname=current_user"
            )
        )
        input_id = await persist_input(db, owner, selected=True)
        await assert_retained(db, owner, input_id, "pending")

    await asyncio.to_thread(command.upgrade, config, _I52)
    assert_catalog(lab, _I52, guard=True)
    async with tenant_session(owner.context, maker=sessions) as db:
        await assert_retained(db, owner, input_id, "pending")
        with pytest.raises(IntegrityError) as rejected:
            await claim_without_pin(db, owner, input_id)
        assert getattr(rejected.value.orig, "sqlstate", None) == "23514"
        await db.rollback()

    with pytest.raises(RuntimeError, match=_REFUSAL):
        await asyncio.to_thread(command.downgrade, config, _I51)
    assert_catalog(lab, _I52, guard=True)
    async with tenant_session(owner.context, maker=sessions) as db:
        await assert_retained(db, owner, input_id, "pending")
        queue = await deployed_table(db, "conversation_run_inputs")
        await db.execute(
            queue.update()
            .where(queue.c.id == input_id)
            .values(status="canceled", updated_at=utc_now_naive())
        )
        await db.commit()

    await asyncio.to_thread(command.downgrade, config, _I51)
    assert_catalog(lab, _I51, guard=False)
    await asyncio.to_thread(command.upgrade, config, _I52)
    assert_catalog(lab, _I52, guard=True)
    async with tenant_session(owner.context, maker=sessions) as db:
        await assert_retained(db, owner, input_id, "canceled")


async def test_upgrade_fails_only_unstarted_ambiguous_claim_and_preserves_worker_ownership(
    lab: RlsLab, config: Config, sessions: async_sessionmaker[AsyncSession]
) -> None:
    owner = actor(lab, lab.tenant_a)
    default = actor(lab, lab.tenant_b)
    active = actor(lab, lab.tenant_a)
    await asyncio.to_thread(command.downgrade, config, _I51)
    async with tenant_session(owner.context, maker=sessions) as db:
        input_id = await persist_input(db, owner, selected=True)
        run_id = await claim_without_pin(db, owner, input_id)
        before = await saved_rows(db, owner)

    # This original claim carries positive evidence that the worker observed the default branch.
    async with tenant_session(default.context, maker=sessions) as db:
        default_input = await persist_input(db, default, selected=False)
        await claim_without_pin(db, default, default_input, attested_default=True)
        await db.execute(
            sa.update(Conversation)
            .where(Conversation.id == default.conversation)
            .values(active_branch_checkpoint_id=_SELECTED)
        )
        await db.commit()
        default_before = await saved_rows(db, default)

    async with tenant_session(active.context, maker=sessions) as worker:
        active_input = await persist_input(worker, active, selected=True)
        active_run = await claim_without_pin(worker, active, active_input)
        now = utc_now_naive()
        await worker.execute(
            sa.update(ConversationRun)
            .where(ConversationRun.id == active_run)
            .values(
                status="running",
                worker_instance_id="current-worker",
                owner_generation=1,
                owner_token=uuid4(),
                started_at=now,
                heartbeat_at=now,
            )
        )
        active_before = await saved_rows(worker, active)
        # The worker owns the row before the migration can obtain its lock. Observe PostgreSQL's
        # actual lock wait before letting the worker commit its new execution state.
        upgrading = asyncio.create_task(asyncio.to_thread(command.upgrade, config, _I52))
        try:
            async with asyncio.timeout(30):
                while not await worker.scalar(
                    sa.text(
                        "SELECT EXISTS (SELECT FROM pg_locks WHERE NOT granted "
                        "AND pg_backend_pid() = ANY(pg_blocking_pids(pid)))"
                    )
                ):
                    if upgrading.done():
                        await upgrading
                        pytest.fail("The migration completed before the worker released its lock")
                    await asyncio.sleep(0.02)
        finally:
            await worker.commit()
            await upgrading

    assert_catalog(lab, _I52, guard=True)
    async with tenant_session(active.context, maker=sessions) as db:
        assert await saved_rows(db, active) == active_before
    async with tenant_session(default.context, maker=sessions) as db:
        assert await saved_rows(db, default) == default_before
    async with tenant_session(owner.context, maker=sessions) as db:
        after = await saved_rows(db, owner)
        old_room, old_input, old_run, old_receipt = before
        room, queued, failed, receipt = after
        assert (room, receipt) == (old_room, old_receipt)
        revision = old_input["revision"]
        assert isinstance(revision, int)
        assert queued == {
            **old_input,
            "status": "failed",
            "revision": revision + 1,
            "updated_at": queued["updated_at"],
        }
        assert failed["completed_at"] and failed["error_message"]
        assert failed == {
            **old_run,
            "status": "failed",
            "is_active": False,
            "error_code": "queue_branch_unpinned",
            "error_message": failed["error_message"],
            "updated_at": failed["updated_at"],
            "completed_at": failed["completed_at"],
        }
        assert queued["id"] == receipt["input_id"] == input_id
        assert queued["run_id"] == failed["id"] == run_id
        assert receipt["public_run_id"] == _PUBLIC

    await asyncio.to_thread(command.downgrade, config, _I51)
    assert_catalog(lab, _I51, guard=False)
    await asyncio.to_thread(command.upgrade, config, _I52)
    async with tenant_session(owner.context, maker=sessions) as db:
        assert await saved_rows(db, owner) == after


async def test_upgrade_preserves_existing_execution_evidence_and_unmatched_claims(
    lab: RlsLab, config: Config, sessions: async_sessionmaker[AsyncSession]
) -> None:
    now = utc_now_naive()
    updates = (
        {"runtime_materialized_at": now, "runtime_materialization_sha256": "0" * 64},
        {"cancel_requested_at": now},
        {"status": "completed", "completed_at": now, "is_active": False},
        {"metadata_json": {"queue_input_id": str(uuid4()), "client_request_id": "other"}},
        {"last_event_id": "previous-turn/1"},
    )
    snapshots = []
    scenarios = [(actor(lab, lab.tenant_a), values) for values in updates]
    await asyncio.to_thread(command.downgrade, config, _I51)
    for owner, values in scenarios:
        async with tenant_session(owner.context, maker=sessions) as db:
            input_id = await persist_input(db, owner, selected=True)
            run_id = await claim_without_pin(db, owner, input_id)
            await db.execute(
                sa.update(ConversationRun).where(ConversationRun.id == run_id).values(**values)
            )
            await db.commit()
            snapshots.append((owner, await saved_rows(db, owner)))

    await asyncio.to_thread(command.upgrade, config, _I52)
    with pytest.raises(RuntimeError, match=_REFUSAL):
        await asyncio.to_thread(command.downgrade, config, _I51)
    assert_catalog(lab, _I52, guard=True)
    for owner, before in snapshots:
        async with tenant_session(owner.context, maker=sessions) as db:
            assert await saved_rows(db, owner) == before
