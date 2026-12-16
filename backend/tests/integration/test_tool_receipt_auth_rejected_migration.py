"""3-7, 3-A10 on PostgreSQL: a tool receipt records ``auth_rejected`` only after the revision,
and the revision is not downgraded while such a receipt exists."""

from uuid import UUID

import pytest
import sqlalchemy as sa
from sqlalchemy.engine import Connection

from alembic import command
from app.config import settings
from app.models.conversation_run import ConversationRunToolReceipt
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.integration.room_work_graph import insert_work_graph
from tests.integration.test_room_schema_migration import _reject

BEFORE = "i107_merge_waits_and_shares"
TARGET = "i107_tool_receipt_auth_rejected"
_CHECK = "ck_run_tool_receipt_status"
_RECEIPT = ConversationRunToolReceipt


def _receipt(
    graph: dict[str, UUID], call_id: str, status: str, *, effect: str = "external_write"
) -> sa.Insert:
    return sa.insert(_RECEIPT).values(
        run_id=graph["conversation_runs"],
        tool_call_id=call_id,
        tenant_id=graph["tenants"],
        org_id=graph["organizations"],
        owner_generation=1,
        tool_name="gmail_send",
        arguments_sha256="a" * 64,
        effect_kind=effect,
        status=status,
        result_json={"content": "kept"} if status != "started" else None,
    )


def _receipts(db: Connection) -> list[tuple[str, str, object]]:
    rows = db.execute(
        sa.select(_RECEIPT.tool_call_id, _RECEIPT.status, _RECEIPT.result_json).order_by(
            _RECEIPT.tool_call_id
        )
    )
    return [(call, status, result) for call, status, result in rows]


def test_auth_rejected_receipts_need_the_revision_and_hold_its_downgrade(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with rls_lab(revision=BEFORE) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config = alembic_config(lab.admin_url)
        with lab.admin.begin() as db:
            graph = insert_work_graph(db, lab.tenant_a)
            db.execute(_receipt(graph, "call-read", "completed", effect="read"))
            db.execute(_receipt(graph, "call-write", "started"))
            _reject(
                db, _receipt(graph, "call-rejected", "auth_rejected"), "23514", constraint=_CHECK
            )
            legacy = _receipts(db)

        command.upgrade(config, TARGET)
        with lab.admin.begin() as db:
            db.execute(_receipt(graph, "call-rejected", "auth_rejected"))
            _reject(db, _receipt(graph, "call-other", "refused"), "23514", constraint=_CHECK)
            assert _receipts(db) == [
                legacy[0],
                ("call-rejected", "auth_rejected", {"content": "kept"}),
                legacy[1],
            ]

        with pytest.raises(RuntimeError, match=TARGET):
            command.downgrade(config, BEFORE)
        with lab.admin.begin() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == TARGET
            assert len(_receipts(db)) == 3
            db.execute(sa.delete(_RECEIPT).where(_RECEIPT.status == "auth_rejected"))

        command.downgrade(config, BEFORE)
        with lab.admin.begin() as db:
            assert db.scalar(sa.text("SELECT version_num FROM alembic_version")) == BEFORE
            assert _receipts(db) == legacy
            _reject(
                db, _receipt(graph, "call-rejected", "auth_rejected"), "23514", constraint=_CHECK
            )
        command.upgrade(config, TARGET)
