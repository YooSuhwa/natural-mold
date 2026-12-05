"""Exact-20 live ORM parity against the independently executed frozen m83 DDL."""

from uuid import uuid4

import sqlalchemy as sa

from app.database import Base
from app.migrations.org_authz_v1.contracts import M81_SCOPED, SHARED, TENANT_ONLY
from tests.authz.scope_migration_fixture import execute, prepare_m80

_F04_MODES = {"credential_mode": False, "credential_definition_key": True}  # m87 (F-04)
_MEMORY_SHAPE = {
    "kind": False,
    "subject": False,
    "subject_label": True,
    "topic": True,
    "origin": False,
    "sensitivity": False,
    "flags": False,
    "occurred_start": True,
    "occurred_end": True,
    "valid_until": True,
}
_B08_ADDED_COLUMN_NULLABILITY = {
    "builder_sessions": {"conversation_id": True, "room_return_task_id": True},
    "conversations": {
        "agent_archived_at_snapshot": True,
        "agent_lifecycle_state": False,
        "agent_purged_at": True,
        "memory_external_content_at": True,  # 순번 15 (i21, memory plan 5.3-1)
        "assistant_target_id": True,
        "assistant_panel": True,
        "assistant_initial_text": True,
        "assistant_creation_digest": True,
        "workflow_edit_target_id": True,
    },
    # tool-governance (i36, plan 3.3): the tool's / server's own approval default.
    # i38 (plan 3.7): registration review state; a server keeps the approved fingerprint.
    "tools": {**_F04_MODES, "approval_default": True, "registration_state": False},
    "mcp_servers": {
        **_F04_MODES,
        "approval_default": True,
        "registration_state": False,
        "registration_fingerprint": True,
    },
    "skills": {"approval_default": True},  # i39 (plan 3.8): the skill's own default
    "message_attachments": {"content_sha256": True},  # i44: existing attachments have no digest
    "credentials": {"allowed_hosts": True},
    "agents": {
        "llm_credential_delegated_by": True,  # F-01 (m86)
        "office_appearance": True,  # i100: an uncustomized agent uses its default appearance.
        "office_appearance_version": False,
    },
    "agent_triggers": {"approval_policy": False},  # 순번 13 (i18, plan 17.3)
    "agent_deployments": {"approval_policy": False},  # 순번 21 (i20, plan 17.3)
    # 순번 15 (i21, memory plan 5.1): what a memory is, its origin and approval.
    "memory_records": {
        **_MEMORY_SHAPE,
        "title": True,
        "pinned": False,
        "importance": False,
        "episode_ref": True,
        "superseded_by_id": True,
        "approved_by": True,
        "approved_at": True,
        "approval_channel": True,
        "revoked_by": True,
        "revoked_at": True,
        "revoke_reason": True,
        "last_recalled_at": True,
        "recall_count": False,
        # 순번 15 (i22, memory plan 5.4-11): Korean terms for keyword recall.
        "search_tokens": True,
        "search_tokens_analyzer": True,
    },
    "memory_proposals": {
        **_MEMORY_SHAPE,
        "action": False,
        "target_record_id": True,
        "record_id": True,
        "source_ids": True,
        "profile_change": True,  # 순번 15 (i24, memory plan 5.12)
    },
}
_B08_ADDED_COLUMNS = {name: set(columns) for name, columns in _B08_ADDED_COLUMN_NULLABILITY.items()}
_B08_NULLABILITY_CHANGES = {
    "conversation_artifacts": {"agent_id": (False, True)},
    # I-07: another company's installation keeps its copy as ``source_removed``.
    "marketplace_installations": {"item_id": (False, True), "version_id": (False, True)},
}
_B08_REMOVED_FOREIGN_KEYS = {
    "conversation_artifacts": {(("agent_id",), ("agents.id",), "CASCADE")},
}
_B08_ADDED_FOREIGN_KEYS = {
    "builder_sessions": {
        (("conversation_id",), ("conversations.id",), "SET NULL"),
        (("room_return_task_id",), ("room_tasks.id",), "SET NULL"),
    },
    "conversations": {
        (("assistant_target_id",), ("agents.id",), "SET NULL"),
        (("workflow_edit_target_id",), ("workflows.id",), "SET NULL"),
    },
    "conversation_artifacts": {(("agent_id",), ("agents.id",), "SET NULL")},
    "agents": {(("llm_credential_delegated_by",), ("users.id",), "SET NULL")},  # F-01
    # 순번 15 (i21): supersession, approver and revoker.
    "memory_records": {
        (("superseded_by_id",), ("memory_records.id",), "SET NULL"),
        (("approved_by",), ("users.id",), "SET NULL"),
        (("revoked_by",), ("users.id",), "SET NULL"),
    },
    "memory_proposals": {
        (("target_record_id",), ("memory_records.id",), "SET NULL"),
        (("record_id",), ("memory_records.id",), "SET NULL"),
    },
}


def _foreign_keys(table: sa.Table) -> set[tuple[tuple[str, ...], tuple[str, ...], str | None]]:
    return {
        (
            tuple(element.parent.name for element in constraint.elements),
            tuple(element.target_fullname for element in constraint.elements),
            constraint.ondelete,
        )
        for constraint in table.foreign_key_constraints
    }


def _scope_checks(table: sa.Table) -> set[tuple[str, str]]:
    return {
        (str(constraint.name), "".join(str(constraint.sqltext).split()).lower())
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
        and constraint.name is not None
        and (
            "org_" in str(constraint.name)
            or "tenant" in str(constraint.name)
            or str(constraint.name) in {"ck_credentials_scope", "ck_agents_monthly_spend_limit"}
        )
    }


def test_exact_twenty_private_models_match_frozen_m83_columns_scope_and_foreign_keys() -> None:
    # Given the independently executed, frozen deployable scope migration chain.
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            prepare_m80(connection)
            for revision in (
                "m81_org_scope_columns",
                "m82_default_org_backfill",
                "m83_org_scope_not_null",
            ):
                execute(connection, revision)
            expected = sa.MetaData()
            expected.reflect(connection, only=M81_SCOPED)
        # When each of the exact twenty deployed scoped tables is compared with live ORM.
        assert len(set(M81_SCOPED)) == 20
        assert len(set(SHARED)) == 6
        assert len(set(TENANT_ONLY)) == 3
        for name in M81_SCOPED:
            source, live = expected.tables[name], Base.metadata.tables[name]
            source_columns = set(source.c.keys())
            live_columns = set(live.c.keys())
            # Then only the exact reviewed B08 forward columns differ from frozen m83.
            added_columns = live_columns - source_columns
            assert added_columns == _B08_ADDED_COLUMNS.get(name, set()), name
            assert {
                column: live.c[column].nullable for column in added_columns
            } == _B08_ADDED_COLUMN_NULLABILITY.get(name, {}), name
            assert source_columns - live_columns == set(), name
            nullability_changes = {
                column: (source.c[column].nullable, live.c[column].nullable)
                for column in source_columns
                if source.c[column].nullable != live.c[column].nullable
            }
            assert nullability_changes == _B08_NULLABILITY_CHANGES.get(name, {}), name
            source_foreign_keys = _foreign_keys(source)
            live_foreign_keys = _foreign_keys(live)
            assert source_foreign_keys - live_foreign_keys == _B08_REMOVED_FOREIGN_KEYS.get(
                name, set()
            ), name
            assert live_foreign_keys - source_foreign_keys == _B08_ADDED_FOREIGN_KEYS.get(
                name, set()
            ), name
            assert _scope_checks(source) == _scope_checks(live), name
            for key in ("org_id", "tenant_id"):
                assert live.c[key].default is None and live.c[key].server_default is None, name
    finally:
        engine.dispose()


def test_i44_attachment_digest_matches_the_model_and_preserves_existing_rows() -> None:
    tables = sa.MetaData()
    old_id = uuid4()
    for name in (
        "message_attachments",
        "conversations",
        "conversation_runs",
        "conversation_run_inputs",
        "token_usages",
    ):
        sa.Table(name, tables, sa.Column("id", sa.Uuid(), primary_key=True))
    engine = sa.create_engine("sqlite://")
    try:
        with engine.begin() as connection:
            tables.create_all(connection)
            connection.execute(tables.tables["message_attachments"].insert(), {"id": old_id})
            execute(connection, "i44_chat_image_descriptions")
            migrated = sa.Table("message_attachments", sa.MetaData(), autoload_with=connection)
            live = Base.metadata.tables["message_attachments"]
            for digest in (migrated.c.content_sha256, live.c.content_sha256):
                assert digest.type.compile(dialect=connection.dialect) == "VARCHAR(64)"
                assert digest.nullable and digest.server_default is None
            assert connection.execute(
                sa.select(migrated.c.id, migrated.c.content_sha256)
            ).one() == (
                old_id.hex,
                None,
            )
            execute(connection, "i44_chat_image_descriptions", downgrade=True)
            restored = sa.Table("message_attachments", sa.MetaData(), autoload_with=connection)
            assert list(restored.c.keys()) == ["id"]
            assert connection.scalar(sa.select(restored.c.id)) == old_id.hex
    finally:
        engine.dispose()
