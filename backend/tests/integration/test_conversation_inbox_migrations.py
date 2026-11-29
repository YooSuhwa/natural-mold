"""Existing companies keep their opt-ins across the three inbox migrations on PostgreSQL."""

import asyncio
from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import MetaData, create_engine, insert, inspect, select, text, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.config import settings
from app.models.conversation import Conversation
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.organization import Tenant
from app.schemas.independent_chat_job import IndependentJobCreate
from app.services.independent_jobs import accept_independent_job
from tests.authz.i06_rls_lab import BACKEND, RlsLab, async_url, rls_lab
from tests.feature_setting_helpers import company_allows_independent_work
from tests.integration.test_independent_chat_job_idempotency import _accepted_parent

pytestmark = pytest.mark.integration


def migration_config(lab: RlsLab) -> Config:
    # Exercise this part of the upgrade as an ordinary table owner, subject to FORCE RLS.
    # The throwaway role already has DML grants, but no superuser or BYPASSRLS privilege.
    with lab.admin.begin() as db:
        for table in (
            "conversation_run_inputs",
            "conversation_run_steers",
            "independent_chat_jobs",
        ):
            db.exec_driver_sql(f'ALTER TABLE {table} OWNER TO "{lab.role}"')
        db.exec_driver_sql(f'GRANT CREATE ON SCHEMA public TO "{lab.role}"')
    engine = create_engine(lab.app_url)
    try:
        with engine.connect() as db:
            assert db.execute(
                text("select rolsuper, rolbypassrls from pg_roles where rolname=current_user")
            ).one() == (False, False)
            assert db.execute(
                text(
                    "select relrowsecurity, relforcerowsecurity from pg_class "
                    "where oid='tenants'::regclass"
                )
            ).one() == (True, True)
            assert db.scalar(select(Tenant.id).limit(1)) is None
    finally:
        engine.dispose()
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    cfg.attributes["database_url"] = async_url(lab.app_url)
    return cfg


def test_inbox_upgrade_preserves_tenant_choices(monkeypatch: pytest.MonkeyPatch) -> None:
    with rls_lab() as lab:
        cfg = migration_config(lab)

        personal, existing = uuid4(), uuid4()
        notices = "chat.work_notifications"
        tasks = "agents.async_subagents"
        stored = {
            lab.tenant_a: {"unrelated": 4},
            lab.tenant_b: {"features": {notices: False, "other": True}},
            personal: {"kind": "personal"},
            existing: {"features": {notices: True, tasks: False}},
        }
        with lab.admin.begin() as db:
            for tenant in (personal, existing):
                db.execute(
                    insert(Tenant).values(
                        id=tenant,
                        name="Tenant",
                        slug=tenant.hex,
                        secrets_namespace=f"tenants/{tenant}",
                    )
                )
        for jobs, notifications in ((False, False), (True, False), (False, True), (True, True)):
            command.downgrade(cfg, "i57_guardrail_warning_history")
            columns = inspect(lab.admin).get_columns("conversation_run_inputs")
            assert {"delivery_key", "reply_state"}.isdisjoint(c["name"] for c in columns)
            with lab.admin.begin() as db:
                for tenant_id, previous in stored.items():
                    db.execute(
                        update(Tenant).where(Tenant.id == tenant_id).values(settings=previous)
                    )
            monkeypatch.setattr(settings, "independent_chat_jobs_enabled", jobs)
            monkeypatch.setattr(settings, "chat_work_notifications_enabled", notifications)
            command.upgrade(cfg, "i60_conversation_message_replies")
            expected = stored.copy()
            if jobs and notifications:
                expected[lab.tenant_a] = {"unrelated": 4, "features": {notices: True, tasks: True}}
                expected[lab.tenant_b] = {"features": {notices: False, "other": True, tasks: True}}
            with lab.admin.connect() as db:
                assert (
                    dict(
                        db.execute(select(Tenant.id, Tenant.settings).where(Tenant.id.in_(stored)))
                        .tuples()
                        .all()
                    )
                    == expected
                )


async def seed_old_job(lab: RlsLab) -> None:
    engine = create_async_engine(async_url(lab.admin_url))
    try:
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        ctx, parent_id, run_id, child_id = await _accepted_parent(sessions)
        async with sessions() as db:
            parent = await db.get(Conversation, parent_id)
            assert parent is not None
            await accept_independent_job(
                db,
                parent,
                run_id,
                IndependentJobCreate(
                    request_id=uuid4(), target_id=child_id, instruction="User task"
                ),
                ctx,
            )
            db.add(
                ConversationRunSteer(
                    conversation_id=parent_id,
                    run_id=run_id,
                    user_id=ctx.user_id,
                    org_id=ctx.org_id,
                    tenant_id=ctx.tenant_id,
                    client_request_id=uuid4(),
                    sequence=1,
                    text="User steer",
                )
            )
            await db.commit()
    finally:
        await engine.dispose()


def test_inbox_downgrade_preserves_accepted_work(monkeypatch: pytest.MonkeyPatch) -> None:
    # A user-started independent job, its input, and a user steer work on i57.
    # Substituting new delivery/ownership data on those same rows must prevent its loss.
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    monkeypatch.setattr(settings, "chat_work_notifications_enabled", True)
    company_allows_independent_work(monkeypatch)
    with rls_lab() as lab:
        asyncio.run(seed_old_job(lab))
        cfg = migration_config(lab)
        catalog = MetaData()
        catalog.reflect(
            lab.admin,
            only=("independent_chat_jobs", "conversation_run_inputs", "conversation_run_steers"),
            resolve_fks=False,
        )

        def saved_rows() -> dict[str, dict[str, object]]:
            with lab.admin.connect() as db:
                return {
                    name: dict(db.execute(select(table)).mappings().one())
                    for name, table in catalog.tables.items()
                }

        before = saved_rows()
        for name, column, new_value, previous, target in (
            ("conversation_run_inputs", "reply_state", "sent", None, "i59_async_subagent_tasks"),
            (
                "conversation_run_steers",
                "reply_state",
                "expected",
                None,
                "i59_async_subagent_tasks",
            ),
            ("independent_chat_jobs", "origin", "agent", "user", "i58_conversation_inbox_sources"),
            (
                "conversation_run_inputs",
                "delivery_key",
                "child-delivery",
                None,
                "i57_guardrail_warning_history",
            ),
            (
                "conversation_run_steers",
                "source",
                "conversation_message",
                "user_steer",
                "i57_guardrail_warning_history",
            ),
        ):
            table = catalog.tables[name]
            with lab.admin.begin() as db:
                db.execute(update(table).values({column: new_value}))
            with pytest.raises(RuntimeError, match="Cannot downgrade"):
                command.downgrade(cfg, target)
            with lab.admin.begin() as db:
                assert (
                    db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
                    == "i60_conversation_message_replies"
                )
                assert db.scalar(select(table.c[column])) == new_value
                db.execute(update(table).values({column: previous}))

        command.downgrade(cfg, "i57_guardrail_warning_history")
        command.upgrade(cfg, "i60_conversation_message_replies")
        assert saved_rows() == before
