"""Existing companies keep their opt-ins across the three inbox migrations on PostgreSQL."""

from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import create_engine, insert, inspect, select, text, update

from alembic import command
from app.config import settings
from app.models.organization import Tenant
from tests.authz.i06_rls_lab import BACKEND, RlsLab, async_url, rls_lab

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
