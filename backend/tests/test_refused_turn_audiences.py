"""Who reads a refused turn as written: the owner only.

The owner's history keeps what they wrote. A shared link shows the placeholder and the notice.
Anything that feeds a model (follow-up suggestions, another conversation's context) gets the
placeholder without the notice.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Literal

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
    assert [r.withhold_public_artifacts for r in responses] == [
        True,
        True,
        True,
        True,
        False,
        False,
    ]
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


@pytest.mark.asyncio
@pytest.mark.parametrize("audience", ["viewer", "model"])
async def test_purged_history_obeys_its_audience(
    db: AsyncSession, tmp_path: Path, audience: Literal["viewer", "model"]
) -> None:
    from sqlalchemy import select

    from app.models.conversation import Conversation
    from app.models.conversation_history import ConversationHistoryCheckpoint
    from tests.conversation_history_fixture import seed_purged_history

    await _seed_conversation(db)
    seeded = await seed_purged_history(db, tmp_path)
    conversation = await db.get(Conversation, seeded.conversation_id)
    row = await db.scalar(
        select(ConversationHistoryCheckpoint).where(
            ConversationHistoryCheckpoint.conversation_id == seeded.conversation_id
        )
    )
    messages, _, _ = _history()
    assert row is not None and conversation is not None
    row.messages = [m.model_dump(mode="json") for m in messages]
    await db.flush()

    result = await list_messages_from_checkpointer(
        db, conversation, context=unit_context(TEST_USER_ID), audience=audience
    )
    assert [r.content for r in result] == (
        [
            PLACEHOLDER,
            messages[1].content,
            REFUSED_INPUT_TEXT,
            messages[3].content,
            "안녕",
            "안녕하세요!",
        ]
        if audience == "viewer"
        else [PLACEHOLDER, REFUSED_INPUT_TEXT, "안녕", "안녕하세요!"]
    )


@pytest.mark.asyncio
async def test_public_trace_with_full_prompt_after_refusal_is_withheld(db: AsyncSession) -> None:
    from datetime import datetime

    from app.models.message_event import MessageEvent
    from app.services.share_public_view import _filter_public_share_traces

    conv = await _seed_conversation(db)
    messages, _, _ = _history()
    earlier = AIMessage(content="Earlier answer", id=str(uuid.uuid4()))
    displayed = await list_messages_from_checkpointer(
        db,
        conv,
        tree=_tree([earlier, *messages]),
        context=unit_context(TEST_USER_ID),
        audience="viewer",
    )
    traces = [
        MessageEvent(
            assistant_msg_id=m.id,
            conversation_id=conv.id,
            events=[{"data": text}],
            created_at=datetime.now(),
        )
        for m, text in ((earlier, "safe"), (messages[-1], BLOCKED))
    ]
    result = _filter_public_share_traces(traces, conversation_id=conv.id, messages=displayed)
    assert [trace.assistant_msg_id for trace in result] == [earlier.id]


def test_sibling_tool_result_refusal_protects_the_same_result_on_a_fork() -> None:
    from langchain_core.messages import ToolMessage

    from app.guardrails.history import BLOCKED_RESULT, viewer_copy

    result = ToolMessage(content=BLOCKED, artifact={"text": BLOCKED}, tool_call_id="c1")
    notice = ToolMessage(
        content="notice", tool_call_id="c1", response_metadata={BLOCKED_RESULT: True}
    )
    projected = viewer_copy([result], branch_records=[notice])[0]
    assert isinstance(projected, ToolMessage)
    assert projected.content == PLACEHOLDER and projected.tool_call_id == "c1"
    assert projected.artifact is None
