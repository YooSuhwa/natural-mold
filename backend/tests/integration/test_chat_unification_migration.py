"""Exercise the chat cutover with a paused conversation and an unlinked legacy builder."""

from uuid import UUID, uuid4

from alembic.config import Config
from sqlalchemy import MetaData, Table, func, select
from sqlalchemy.engine import Connection

from alembic import command
from tests.authz.i06_rls_lab import BACKEND, async_url, rls_lab

TARGET = "i67_workflow_edit_conversation"
NEW_COLUMNS = {
    "conversation_runs": set(),
    "conversation_run_steers": {"queue_if_completed"},
    "builder_sessions": {"conversation_id"},
    "conversations": {
        "assistant_target_id",
        "assistant_panel",
        "assistant_initial_text",
        "assistant_creation_digest",
        "workflow_edit_target_id",
    },
}


def seed_legacy_chat(db: Connection) -> dict[str, UUID]:
    meta = MetaData()

    def insert(table_name: str, **values: object) -> UUID:
        table = Table(table_name, meta, autoload_with=db)
        key = uuid4()
        db.execute(table.insert().values(id=key, **values))
        return key

    organizations = Table("organizations", meta, autoload_with=db)
    org, tenant = db.execute(select(organizations.c.id, organizations.c.tenant_id).limit(1)).one()
    user = insert("users", email="fixture@example.invalid", name="Legacy", created_at=func.now())
    scope = {"org_id": org, "tenant_id": tenant, "user_id": user}
    times = {"created_at": func.now(), "updated_at": func.now()}
    model = insert("models", provider="openai", model_name="fixture", display_name="Fixture")
    agent = insert(
        "agents",
        **scope,
        **times,
        name="Legacy",
        system_prompt="Fixture",
        model_id=model,
        status="active",
        runtime_name="fixture",
    )
    conversation = insert(
        "conversations",
        **scope,
        **times,
        agent_id=agent,
        agent_name_snapshot="Legacy",
        unread_count=0,
        last_activity_source="assistant",
        last_activity_at=func.now(),
    )
    run = insert(
        "conversation_runs",
        user_id=user,
        conversation_id=conversation,
        source="chat",
        status="interrupted",
    )
    steer = insert(
        "conversation_run_steers",
        **scope,
        conversation_id=conversation,
        run_id=run,
        client_request_id=uuid4(),
        sequence=1,
        text="Legacy steer",
        created_at=func.now(),
    )
    builder = insert(
        "builder_sessions",
        **scope,
        **times,
        user_request="Legacy builder",
        status="building",
        current_phase=2,
        project_path="fixture",
    )
    return {
        "builder_sessions": builder,
        "conversation_runs": run,
        "conversation_run_steers": steer,
        "conversations": conversation,
    }


def stored_rows(db: Connection, ids: dict[str, UUID]) -> dict[str, dict]:
    meta = MetaData()
    rows = {}
    for name, key in ids.items():
        table = Table(name, meta, autoload_with=db)
        rows[name] = dict(db.execute(select(table).where(table.c.id == key)).mappings().one())
    return rows


def test_upgrade_preserves_pre_unification_rows() -> None:
    with rls_lab() as lab:
        cfg = Config(str(BACKEND / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND / "alembic"))
        cfg.attributes["database_url"] = async_url(lab.admin_url)
        command.downgrade(cfg, "i63_ag_ui_run_display")
        with lab.admin.begin() as db:
            ids = seed_legacy_chat(db)
            before = stored_rows(db, ids)
        for _ in range(2):
            command.upgrade(cfg, TARGET)
            with lab.admin.connect() as db:
                assert (
                    db.exec_driver_sql("SELECT version_num FROM alembic_version").scalar_one()
                    == TARGET
                )
                after = stored_rows(db, ids)
            for name, old in before.items():
                added = NEW_COLUMNS[name]
                assert added.isdisjoint(old)
                assert after[name] == {**old, **dict.fromkeys(added)}
