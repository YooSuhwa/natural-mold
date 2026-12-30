"""Pinned share links on PostgreSQL: the real checkpointer, and links made before pins."""

import os
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
import sqlalchemy as sa
from alembic.script import ScriptDirectory
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
from langgraph.graph import START, MessagesState, StateGraph
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from alembic import command
from app.config import settings
from app.models.conversation import Conversation
from app.models.share_link import ShareLink
from app.services.thread_branch_service import (
    build_message_tree,
    build_snapshot_tree,
    checkpoint_at,
)
from tests.authz.head_template_database import alembic_config
from tests.authz.i06_rls_lab import async_url, rls_lab
from tests.authz.test_goal_rls_integration import _actor, _conversation

pytestmark = pytest.mark.integration

TARGET = "sh01_share_snapshot"
COLUMNS = {"checkpoint_id", "snapshot_title", "snapshot_at"}


def _answer(state: MessagesState) -> MessagesState:
    return {"messages": [AIMessage(f"{state['messages'][-1].content} 답")]}


async def test_a_pin_and_its_moment_name_the_same_messages() -> None:
    dsn = make_url(os.environ["INTEGRATION_DATABASE_URL"]).set(drivername="postgresql")
    thread = str(uuid4())
    async with AsyncPostgresSaver.from_conn_string(
        dsn.render_as_string(hide_password=False)
    ) as saver:
        await saver.setup()
        builder = StateGraph(MessagesState)
        builder.add_node("answer", _answer)
        builder.add_edge(START, "answer")
        graph = builder.compile(checkpointer=saver)
        config: RunnableConfig = {"configurable": {"thread_id": thread}}
        await graph.ainvoke({"messages": [HumanMessage("첫 질문")]}, config, durability="sync")
        pin = (await build_message_tree(saver, thread)).active_checkpoint_id
        moment = datetime.now(UTC).replace(tzinfo=None)
        await graph.ainvoke({"messages": [HumanMessage("비밀")]}, config, durability="sync")

        assert pin and await checkpoint_at(saver, thread, moment) == pin
        assert await checkpoint_at(saver, thread, moment - timedelta(days=1)) is None
        published = await build_snapshot_tree(saver, thread, pin)
        assert published
        assert [n.message.content for n in published.nodes] == ["첫 질문", "첫 질문 답"]


def test_the_upgrade_keeps_old_links_and_goes_back(monkeypatch: pytest.MonkeyPatch) -> None:
    before = ScriptDirectory.from_config(alembic_config(make_url("postgresql://x"))).get_revision(
        TARGET
    )
    assert before and isinstance(before.down_revision, str)
    with rls_lab(revision=before.down_revision) as lab:
        monkeypatch.setattr(settings, "database_url", async_url(lab.app_url))
        monkeypatch.setattr(settings, "migration_database_url", async_url(lab.admin_url))
        monkeypatch.setattr(settings, "db_rls_enabled", True)
        config, link_id = alembic_config(lab.admin_url), uuid4()
        created = datetime(2026, 12, 1, 9, 30)
        with lab.admin.begin() as db:
            rows = _conversation(db, _actor(db, lab.tenant_a))
            named = sa.update(Conversation).where(Conversation.id == rows.conversation)
            db.execute(named.values(title="공개된 이름"))
            db.execute(
                sa.insert(ShareLink).values(
                    id=link_id,
                    share_token="before-pins",
                    conversation_id=rows.conversation,
                    created_by=rows.owner,
                    org_id=rows.org,
                    tenant_id=rows.tenant,
                    created_at=created,
                )
            )
        command.upgrade(config, TARGET)
        with Session(lab.admin) as session:
            link = session.get_one(ShareLink, link_id)
            assert link.checkpoint_id is None and link.published_at == created
            assert link.snapshot_title == "공개된 이름"
        command.downgrade(config, before.down_revision)
        assert not COLUMNS & {c["name"] for c in sa.inspect(lab.admin).get_columns("share_links")}
