"""3-7, 3-A10: a tool receipt can record a write the provider refused for authentication.

``auth_rejected`` is accepted once the revision is applied; receipts written before it
keep their status and result. The revision is not downgraded while an ``auth_rejected``
receipt exists, since the old constraint would reject it (PostgreSQL:
``tests/integration/test_tool_receipt_auth_rejected_migration.py``).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from types import ModuleType
from typing import Any
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from tests.test_migration_chat_recovery import _prior_schema

TARGET = "i107_tool_receipt_auth_rejected"
_INSERT = sa.text(
    "INSERT INTO conversation_run_tool_receipts "
    "(run_id, tool_call_id, tenant_id, org_id, owner_generation, tool_name, "
    "arguments_sha256, effect_kind, status, result_json, created_at, updated_at) "
    "VALUES (:run, :call, :tenant, :org, 1, 'gmail_send', :digest, :effect, :status, "
    ":result, :moment, :moment)"
)


def _module(revision_id: str) -> ModuleType:
    scripts = ScriptDirectory(str(Path(__file__).resolve().parents[1] / "alembic"))
    revision = scripts.get_revision(revision_id)
    assert revision is not None
    return revision.module


def _apply(db: Connection, step: Callable[[], None]) -> None:
    with Operations.context(MigrationContext.configure(db)):
        step()


def _receipts(db: Connection) -> list[tuple[Any, ...]]:
    return [
        tuple(row)
        for row in db.exec_driver_sql(
            "SELECT tool_call_id, effect_kind, status, result_json "
            "FROM conversation_run_tool_receipts ORDER BY tool_call_id"
        )
    ]


def test_auth_rejected_receipts_are_kept_and_block_the_downgrade() -> None:
    chat_recovery, migration = _module("i43_chat_recovery"), _module(TARGET)
    assert migration.down_revision == "i107_merge_waits_and_shares"
    engine = sa.create_engine("sqlite://")
    tenant, org, run = uuid4(), uuid4(), uuid4()
    row = {
        "run": run.hex,
        "tenant": tenant.hex,
        "org": org.hex,
        "digest": "a" * 64,
        "moment": datetime.now(UTC).isoformat(),
    }
    rejected = {
        **row,
        "call": "call-rejected",
        "effect": "external_write",
        "status": "auth_rejected",
        "result": '{"content": "[MCP Auth Error]"}',
    }
    try:
        with engine.begin() as db:
            db.exec_driver_sql("PRAGMA foreign_keys = ON")
            _prior_schema(db)
            db.exec_driver_sql("INSERT INTO tenants VALUES (?)", (tenant.hex,))
            db.exec_driver_sql("INSERT INTO organizations VALUES (?, ?)", (org.hex, tenant.hex))
            db.exec_driver_sql(
                "INSERT INTO conversation_runs VALUES (?, ?, ?, 'worker')",
                (run.hex, tenant.hex, org.hex),
            )
            _apply(db, chat_recovery.upgrade)
            for call, effect, status, result in (
                ("call-read", "read", "completed", '{"content": "kept"}'),
                ("call-write", "external_write", "started", None),
            ):
                db.execute(
                    _INSERT,
                    {**row, "call": call, "effect": effect, "status": status, "result": result},
                )
            legacy = _receipts(db)
            with pytest.raises(IntegrityError):
                db.execute(_INSERT, rejected)

            _apply(db, migration.upgrade)
            db.execute(_INSERT, rejected)
            for invalid in ({"status": "refused"}, {"effect": "unknown"}, {"org": uuid4().hex}):
                with pytest.raises(IntegrityError):
                    db.execute(_INSERT, {**rejected, "call": "call-invalid", **invalid})
            stored = ("call-rejected", "external_write", "auth_rejected", rejected["result"])
            assert _receipts(db) == [legacy[0], stored, legacy[1]]

            with pytest.raises(RuntimeError, match=TARGET):
                _apply(db, migration.downgrade)
            assert len(_receipts(db)) == 3
            db.exec_driver_sql(
                "DELETE FROM conversation_run_tool_receipts WHERE status = 'auth_rejected'"
            )
            _apply(db, migration.downgrade)
            assert _receipts(db) == legacy
            with pytest.raises(IntegrityError):
                db.execute(_INSERT, rejected)
    finally:
        engine.dispose()
