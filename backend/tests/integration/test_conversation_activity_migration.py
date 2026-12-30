"""Lists follow the last message, and a schedule's answer from before the upgrade is one."""

from datetime import UTC, datetime
from uuid import UUID

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from alembic import command
from app.config import settings
from app.models.conversation import Conversation
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import RlsLab, async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor, _conversation

pytestmark = pytest.mark.integration

TARGET = "co01_conversation_activity"


def _at(hour: int) -> datetime:
    return datetime(2026, 12, 1, hour)


def _order(lab: RlsLab) -> list[tuple[UUID, int]]:
    with Session(lab.admin) as db:
        rows = db.execute(
            sa.select(Conversation.id, Conversation.last_activity_at).order_by(
                Conversation.last_activity_at.desc()
            )
        )
        return [(row.id, row.last_activity_at.astimezone(UTC).hour) for row in rows]


def _indexes(lab: RlsLab) -> set[str | None]:
    return {
        index["name"]
        for index in sa.inspect(lab.admin).get_indexes("conversations")
        if (index["name"] or "").startswith("ix_conversations_owner_org")
    }


def test_the_upgrade_counts_unread_schedule_answers_as_activity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    script = ScriptDirectory.from_config(alembic_config(make_url("postgresql://x")))
    before = script.get_revision(TARGET).down_revision
    assert isinstance(before, str)
    with rls_lab(revision=before) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config, ids = alembic_config(lab.admin_url), []
        with lab.admin.begin() as db:
            actor = _actor(db, lab.tenant_a)
            for activity, unread in ((10, 12), (11, 9), (8, None)):
                row = _conversation(db, actor)
                ids.append(row.conversation)
                db.execute(
                    sa.update(Conversation)
                    .where(Conversation.id == row.conversation)
                    .values(
                        last_activity_at=_at(activity).replace(tzinfo=UTC),
                        last_unread_at=_at(unread) if unread else None,
                    )
                )
        scheduled, chatted, quiet = ids
        command.upgrade(config, TARGET)
        assert _order(lab) == [(scheduled, 12), (chatted, 11), (quiet, 8)]
        assert _indexes(lab) == {"ix_conversations_owner_org_activity"}
        command.downgrade(config, before)
        assert _indexes(lab) == {"ix_conversations_owner_org_updated"}
