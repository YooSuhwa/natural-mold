"""Who reads a refused turn as written: the owner only.

The owner's history keeps what they wrote. A shared link shows the placeholder and the notice.
Anything that feeds a model (follow-up suggestions, another conversation's context) gets the
placeholder without the notice.
"""

from __future__ import annotations

import uuid

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy.ext.asyncio import AsyncSession

from app.guardrails.history import BLOCKED_SLOTS, PLACEHOLDER, REFUSED_INPUT_TEXT, REFUSED_INPUTS
from app.services.chat_service import list_messages_from_checkpointer
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_attachment_message_id_backfill import _seed_conversation, _tree

BLOCKED = "가드레일이 막은 요청 원문"
REFUSED = "정책에 걸리는 요청"


def _history() -> tuple[list, str, str]:
    blocked_id, refused_id = str(uuid.uuid4()), str(uuid.uuid4())
    messages = [
        HumanMessage(content=BLOCKED, id=blocked_id),
        AIMessage(
            content="가드레일 정책(secrets)에 따라 요청을 처리하지 않았습니다.",
            id=str(uuid.uuid4()),
            response_metadata={BLOCKED_SLOTS: [{"id": blocked_id, "kind": "content", "key": []}]},
        ),
        HumanMessage(content=REFUSED, id=refused_id),
        AIMessage(
            content="모델 제공사의 정책에 따라 이 요청에는 답변하지 않았습니다.",
            id=str(uuid.uuid4()),
            response_metadata={REFUSED_INPUTS: [refused_id]},
        ),
        HumanMessage(content="안녕", id=str(uuid.uuid4())),
        AIMessage(content="안녕하세요!", id=str(uuid.uuid4())),
    ]
    return messages, blocked_id, refused_id


@pytest.mark.asyncio
async def test_the_owner_reads_the_history_as_stored(db: AsyncSession) -> None:
    conv = await _seed_conversation(db)
    messages, _, _ = _history()

    responses = await list_messages_from_checkpointer(
        db, conv, user_id=TEST_USER_ID, tree=_tree(messages), context=unit_context(TEST_USER_ID)
    )

    assert [r.content for r in responses] == [m.content for m in messages]


@pytest.mark.asyncio
async def test_a_shared_link_shows_placeholders_and_keeps_the_notices(db: AsyncSession) -> None:
    conv = await _seed_conversation(db)
    messages, _, _ = _history()

    responses = await list_messages_from_checkpointer(
        db,
        conv,
        user_id=None,
        tree=_tree(messages),
        context=unit_context(TEST_USER_ID),
        audience="viewer",
    )

    contents = [r.content for r in responses]
    assert contents[0] == PLACEHOLDER
    assert contents[2] == REFUSED_INPUT_TEXT
    assert contents[1] == messages[1].content
    assert contents[3] == messages[3].content
    assert len(responses) == len(messages)
    assert BLOCKED not in contents and REFUSED not in contents


@pytest.mark.asyncio
async def test_a_model_reads_placeholders_without_the_notices(db: AsyncSession) -> None:
    conv = await _seed_conversation(db)
    messages, _, _ = _history()

    responses = await list_messages_from_checkpointer(
        db,
        conv,
        user_id=TEST_USER_ID,
        tree=_tree(messages),
        context=unit_context(TEST_USER_ID),
        audience="model",
    )

    assert [r.content for r in responses] == [
        PLACEHOLDER,
        REFUSED_INPUT_TEXT,
        "안녕",
        "안녕하세요!",
    ]
