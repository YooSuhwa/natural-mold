"""Existing companies keep their opt-ins across the three inbox migrations on PostgreSQL."""

from uuid import uuid4

import pytest
from alembic.config import Config
from sqlalchemy import MetaData, create_engine, insert, inspect, select, text, update
from sqlalchemy.orm import Session

from alembic import command
from app.config import settings
from app.models.organization import Tenant
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.integration.test_independent_chat_job_storage import _seed as seed_handoffs

pytestmark = pytest.mark.integration


def migration_config(lab: RlsLab) -> Config:
    cfg = alembic_config(lab.admin_url)
    command.downgrade(cfg, "i61_steer_attachments")
    # Exercise this part of the upgrade as an ordinary table owner, subject to FORCE RLS.
    # The throwaway role already has DML grants, but no superuser or BYPASSRLS privilege.
    with lab.admin.begin() as db:
        for table in (
            "conversation_run_inputs",
            "conversation_run_steers",
            "goal_sandboxes",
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
        # ``None``: the environment does not name the switch, so today's default applies.
        combinations = (
            (False, False),
            (True, False),
            (False, True),
            (True, True),
            (None, None),
            (True, None),
            (None, True),
        )
        for jobs, notifications in combinations:
            command.downgrade(cfg, "i57_guardrail_warning_history")
            columns = inspect(lab.admin).get_columns("conversation_run_inputs")
            assert {"delivery_key", "reply_state"}.isdisjoint(c["name"] for c in columns)
            with lab.admin.begin() as db:
                for tenant_id, previous in stored.items():
                    db.execute(
                        update(Tenant).where(Tenant.id == tenant_id).values(settings=previous)
                    )
            _name_switches(
                monkeypatch,
                independent_chat_jobs_enabled=jobs,
                chat_work_notifications_enabled=notifications,
            )
            command.upgrade(cfg, "i60_conversation_message_replies")
            expected = stored.copy()
            # Only an environment that names both on records every existing company. None
            # of these companies has independent work stored, so a default records nothing.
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


def _name_switches(monkeypatch: pytest.MonkeyPatch, **switches: bool | None) -> None:
    """Set each switch as the environment would name it; ``None`` leaves it to the default."""
    named = set(settings.model_fields_set)
    for flag, value in switches.items():
        if value is None:
            named.discard(flag)
            monkeypatch.setattr(settings, flag, type(settings).model_fields[flag].default)
        else:
            named.add(flag)
            monkeypatch.setattr(settings, flag, value)
    # Assigning a field marks it as set; restore what the environment really named last.
    monkeypatch.setattr(settings, "__pydantic_fields_set__", named)


def test_a_default_keeps_the_work_only_for_companies_that_used_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    notices, tasks = "chat.work_notifications", "agents.async_subagents"
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    monkeypatch.setattr(settings, "chat_work_notifications_enabled", True)
    with rls_lab() as lab:
        cfg = seed_legacy_work(lab)
        with lab.admin.connect() as db:
            used = db.scalar(text("select tenant_id from independent_chat_jobs limit 1"))
        assert used is not None
        unused = lab.tenant_b if used != lab.tenant_b else lab.tenant_a
        command.downgrade(cfg, "i58_conversation_inbox_sources")
        with lab.admin.begin() as db:
            db.execute(update(Tenant).where(Tenant.id == used).values(settings={"a": 1}))
            db.execute(
                update(Tenant)
                .where(Tenant.id == unused)
                .values(settings={"features": {"other": True}})
            )
        # An upgrade that names neither switch: the new defaults are on.
        _name_switches(
            monkeypatch, independent_chat_jobs_enabled=None, chat_work_notifications_enabled=None
        )
        command.upgrade(cfg, "i60_conversation_message_replies")
        with lab.admin.connect() as db:
            after = dict(
                db.execute(select(Tenant.id, Tenant.settings).where(Tenant.id.in_((used, unused))))
                .tuples()
                .all()
            )
        assert after[used] == {"a": 1, "features": {notices: True, tasks: True}}
        assert after[unused] == {"features": {"other": True}}


def seed_legacy_work(lab: RlsLab) -> Config:
    command.downgrade(alembic_config(lab.admin_url), "i67_workflow_edit_conversation")
    with Session(lab.admin) as db, db.begin():
        seed_handoffs(db, lab.tenant_a)

    # The legacy inbox has no admission columns. Write its claimed inputs at i61,
    # where they belong, before exercising the historical round trip.
    cfg = migration_config(lab)
    catalog = MetaData()
    with lab.admin.begin() as db:
        catalog.reflect(
            db,
            only=("independent_chat_jobs", "conversation_run_inputs", "conversation_run_steers"),
            resolve_fks=False,
        )
        jobs = db.execute(select(catalog.tables["independent_chat_jobs"])).mappings().all()
        for job in jobs:
            db.execute(
                catalog.tables["conversation_run_inputs"]
                .insert()
                .values(
                    id=uuid4(),
                    conversation_id=job["child_conversation_id"],
                    agent_id=job["child_agent_id"],
                    user_id=job["user_id"],
                    run_id=job["child_run_id"],
                    client_request_id=str(job["id"]),
                    source="chat",
                    status="claimed",
                    priority=0,
                    position=1,
                    revision=1,
                    input_payload={"messages": [{"role": "user", "content": "User task"}]},
                    attachment_ids=[],
                    claimed_at=job["created_at"],
                    created_at=job["created_at"],
                    updated_at=job["created_at"],
                )
            )
        parent = jobs[0]
        db.execute(
            catalog.tables["conversation_run_steers"]
            .insert()
            .values(
                id=uuid4(),
                conversation_id=parent["parent_conversation_id"],
                run_id=parent["parent_run_id"],
                user_id=parent["user_id"],
                org_id=parent["org_id"],
                tenant_id=parent["tenant_id"],
                client_request_id=uuid4(),
                sequence=1,
                text="User steer",
                created_at=parent["created_at"],
            )
        )
    return cfg


def test_inbox_downgrade_preserves_accepted_work(monkeypatch: pytest.MonkeyPatch) -> None:
    # User-started independent jobs, their inputs, and a user steer work on i57.
    # Substituting new delivery/ownership data on those same rows must prevent its loss.
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    monkeypatch.setattr(settings, "chat_work_notifications_enabled", True)
    with rls_lab() as lab:
        cfg = seed_legacy_work(lab)
        with lab.admin.begin() as db:
            db.exec_driver_sql("UPDATE conversation_run_steers SET attachment_ids = '[\"upload\"]'")
        with pytest.raises(RuntimeError, match="instructions carry attachments or references"):
            command.downgrade(cfg, "i60_conversation_message_replies")
        with lab.admin.begin() as db:
            assert (
                db.exec_driver_sql(
                    "SELECT CAST(attachment_ids AS TEXT) FROM conversation_run_steers"
                ).scalar_one()
                == '["upload"]'
            )
            db.exec_driver_sql(
                """UPDATE conversation_run_steers SET attachment_ids = '[]',
                resource_context = '{"references":[]}'"""
            )
        with pytest.raises(RuntimeError, match="instructions carry attachments or references"):
            command.downgrade(cfg, "i60_conversation_message_replies")
        with lab.admin.begin() as db:
            db.exec_driver_sql("UPDATE conversation_run_steers SET resource_context = NULL")
        command.downgrade(cfg, "i60_conversation_message_replies")
        command.upgrade(cfg, "i61_steer_attachments")
        with lab.admin.connect() as db:
            assert db.exec_driver_sql(
                "SELECT CAST(attachment_ids AS TEXT), resource_context FROM conversation_run_steers"
            ).one() == ("[]", None)
        command.downgrade(cfg, "i60_conversation_message_replies")
        catalog = MetaData()
        catalog.reflect(
            lab.admin,
            only=("independent_chat_jobs", "conversation_run_inputs", "conversation_run_steers"),
            resolve_fks=False,
        )

        def saved_rows() -> dict[str, list[dict[str, object]]]:
            with lab.admin.connect() as db:
                return {
                    name: [
                        dict(row)
                        for row in db.execute(select(table).order_by(table.c.id)).mappings()
                    ]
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
                assert set(db.scalars(select(table.c[column]))) == {new_value}
                db.execute(update(table).values({column: previous}))

        command.downgrade(cfg, "i57_guardrail_warning_history")
        command.upgrade(cfg, "i60_conversation_message_replies")
        assert saved_rows() == before
