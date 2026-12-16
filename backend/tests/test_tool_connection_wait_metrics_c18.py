"""Requirement counts of waits saved during a run (rollout "사유별 연결 요구 수", operator
guide 14.3): a checkpoint wait counts each requirement it waits for once, when the
transaction that saves it commits; recording it again, checking it or canceling it counts
nothing more, and a rolled-back savepoint takes its counts with it. Lines carry codes only.
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import connection_requirements as requirements
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services.tool_connection_wait_open import open_checkpoint_wait, record_checkpoint_wait
from app.services.tool_connection_waits import cancel_wait, request_checks
from tests.test_ag_ui_pending_checkpoint import PausedChat
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_tool_connection_wait_checkpoint_p15 import (
    _auth,
    _pause,
    _tick,
    _tool,
    launched,
    web_chat,
)

pytestmark = pytest.mark.asyncio

__all__ = ["chat", "launched", "web_chat"]

METRIC = "metric=tool_connection_requirement"
IN_RUN = f"{METRIC} phase=in_run reason=missing required=true resource_type=tool fixable_by=me"


@pytest.fixture(autouse=True)
def _info(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.INFO)


def _lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [
        record.getMessage() for record in caplog.records if record.getMessage().startswith(METRIC)
    ]


async def test_a_checkpoint_wait_counts_each_requirement_once(
    web_chat: PausedChat, launched: list[UUID], caplog: pytest.LogCaptureFixture
) -> None:
    chat, db = web_chat, web_chat.db
    crm = await _tool(db, chat.conversation.id, "crm")
    mail = await _tool(db, chat.conversation.id, "mail")
    await _pause(chat, crm=_auth(crm), mail=_auth(mail, request="auth-b"))

    wait_id = await record_checkpoint_wait(chat.run.id, chat.context)
    again = await record_checkpoint_wait(chat.run.id, chat.context)

    assert wait_id is not None and again == wait_id
    assert _lines(caplog) == [IN_RUN, IN_RUN]
    secrets = {str(wait_id), str(crm.id), str(mail.id), str(chat.run.id), crm.name, mail.name}
    assert not any(value in line for line in _lines(caplog) for value in secrets)

    await request_checks(db, {wait_id})
    await db.commit()
    await _tick()
    await cancel_wait(
        db, context=chat.context, conversation_id=chat.conversation.id, wait_id=wait_id
    )
    await db.commit()
    assert _lines(caplog) == [IN_RUN, IN_RUN]


async def test_a_checkpoint_wait_that_rolls_back_counts_nothing(
    web_chat: PausedChat, launched: list[UUID], caplog: pytest.LogCaptureFixture
) -> None:
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    await _pause(chat, guard=_auth(tool))
    conversation = await db.get_one(Conversation, chat.conversation.id)
    run = await db.get_one(ConversationRun, chat.run.id)

    async with db.begin_nested() as savepoint:
        assert await open_checkpoint_wait(
            db, context=chat.context, conversation=conversation, run=run
        )
        await savepoint.rollback()
    await db.commit()
    assert _lines(caplog) == []

    assert await open_checkpoint_wait(db, context=chat.context, conversation=conversation, run=run)
    await db.rollback()
    assert _lines(caplog) == []


def _item() -> dict[str, Any]:
    return {
        "phase": "in_run",
        "reason": "missing",
        "required": True,
        "resource": {"type": "tool"},
        "fixable_by": "me",
    }


async def test_a_savepoint_keeps_or_drops_only_its_own_counts(
    db: AsyncSession, caplog: pytest.LogCaptureFixture
) -> None:
    requirements.count_on_commit(db.sync_session, [_item()])
    async with db.begin_nested() as dropped:
        requirements.count_on_commit(db.sync_session, [_item()])
        async with db.begin_nested():
            requirements.count_on_commit(db.sync_session, [_item()])
        await dropped.rollback()
    async with db.begin_nested():
        requirements.count_on_commit(db.sync_session, [_item()])
    assert _lines(caplog) == []

    await db.commit()

    assert _lines(caplog) == [IN_RUN, IN_RUN]
