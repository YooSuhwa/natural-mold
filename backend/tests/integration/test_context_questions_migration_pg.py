"""Rows from before the upgrade stay without a question, and only their owner can add one."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from alembic import command
from app.authz.org_context import OrgContext
from app.config import settings
from app.database import ShieldedAsyncSession
from app.models.conversation_goal import GoalAttempt
from app.models.memory import MemoryRecallRun
from app.services.conversation_goal_worker import keep_goal_question
from app.services.memory_recall import keep_question
from tests.authz.head_template_database import BACKEND, alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor, _conversation, _goal

pytestmark = pytest.mark.integration
TARGET = "q01_context_questions"
KEPT = (
    sa.select(MemoryRecallRun.question_message_id),
    sa.select(GoalAttempt.question_message_id, GoalAttempt.goal_text),
)


def test_a_question_is_added_to_old_rows_and_removed_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = ScriptDirectory(str(BACKEND / "alembic")).get_revision(TARGET)
    assert target and isinstance(target.down_revision, str)
    goal, attempt = uuid4(), uuid4()
    with rls_lab(revision=target.down_revision) as lab:
        with lab.admin.begin() as db:
            rows = _conversation(db, _actor(db, lab.tenant_a))
            db.execute(_goal(rows, goal))
            db.execute(
                sa.insert(GoalAttempt).values(
                    id=attempt, goal_id=goal, goal_version=1, run_id=rows.run
                )
            )
            db.execute(
                sa.insert(MemoryRecallRun).values(
                    run_id=str(rows.run),
                    tenant_id=rows.tenant,
                    org_id=rows.org,
                    user_id=rows.owner,
                    conversation_id=rows.conversation,
                    mode="fresh",
                )
            )
        config = alembic_config(lab.admin_url)
        command.upgrade(config, TARGET)

        def kept() -> list[tuple[object, ...]]:
            with lab.admin.begin() as db:
                return [tuple(db.execute(query).one()) for query in KEPT]

        assert kept() == [(None,), (None, None)]

        owner = OrgContext(org_id=rows.org, tenant_id=rows.tenant, user_id=rows.owner)

        async def answered(context: OrgContext, question: str) -> None:
            app = create_async_engine(async_url(lab.app_url))
            maker = async_sessionmaker(app, class_=ShieldedAsyncSession, expire_on_commit=False)
            monkeypatch.setattr("app.database.async_session", maker)
            try:
                await keep_question(context, str(rows.run), question)
                await keep_goal_question(context, attempt, f"goal of {question}", question)
            finally:
                await app.dispose()

        monkeypatch.setattr(settings, "db_rls_enabled", True)
        asyncio.run(answered(replace(owner, user_id=uuid4()), "stranger"))
        asyncio.run(answered(owner, "q1"))
        assert kept() == [("q1",), ("q1", "goal of q1")]

        command.downgrade(config, target.down_revision)
        with lab.admin.begin() as db:
            columns = {
                (table, column["name"])
                for table in ("memory_recall_runs", "goal_attempts")
                for column in sa.inspect(db).get_columns(table)
            }
        assert not {"question_message_id", "goal_text"} & {name for _, name in columns}

        command.upgrade(config, TARGET)
        assert kept() == [(None,), (None, None)]
