"""A private conversation reply must not read a room's requests or checkpoint."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import event, inspect
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_messages import service
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.services import conversation_run_queue_service
from tests.test_conversation_messages import OWNER, _finish, _pair, _replies, _send
from tests.test_conversation_messages import messages_on as messages_on


@pytest.mark.parametrize("hidden", ["sender", "receiver"])
async def test_c3_send_checks_both_ends_before_following_a_private_run(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, hidden: str
) -> None:
    scope, target = await _pair(db)
    hidden_id = scope.conversation_id if hidden == "sender" else target
    conversation = await db.get_one(Conversation, hidden_id)
    conversation.source = ROOM_SOURCE
    await db.commit()
    origin = AsyncMock(side_effect=AssertionError("read private run lineage"))
    monkeypatch.setattr(service, "origin_run", origin)
    with pytest.raises(service.SendRefused):
        await _send(db, scope, target)
    origin.assert_not_awaited()
    assert await _replies(db, target) == []


@pytest.mark.parametrize("hidden", ["sender", "receiver"])
@pytest.mark.parametrize("recovered", [False, True])
async def test_stale_c3_receipt_cannot_open_either_room_endpoint(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    hidden: str,
    recovered: bool,
    messages_on: AsyncMock,
) -> None:
    scope, target = await _pair(db)
    receipt = await _send(db, scope, target)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=target, context=OWNER
    )
    assert claimed is not None and claimed.input.id == receipt.queued.id
    await _finish(db, claimed.run)
    room = await db.get_one(Conversation, scope.conversation_id if hidden == "sender" else target)
    room.source = ROOM_SOURCE
    await db.commit()

    answer = AsyncMock()
    monkeypatch.setattr(service, "_answer", answer)
    monkeypatch.setattr(service, "_scan_after", None)
    payloads: list[str] = []

    def inspect_load(obj: ConversationRunInput | ConversationRunSteer, _context: object) -> None:
        field = "input_payload" if isinstance(obj, ConversationRunInput) else "text"
        if field not in inspect(obj).unloaded:
            payloads.append(field)

    for model in (ConversationRunInput, ConversationRunSteer):
        event.listen(model, "load", inspect_load)
    try:
        if recovered:
            await service.recover_replies()
        else:
            await service.reply_after_run(claimed.run.id, OWNER)
    finally:
        for model in (ConversationRunInput, ConversationRunSteer):
            event.remove(model, "load", inspect_load)
    assert payloads == []
    answer.assert_not_awaited()
    messages_on.assert_not_awaited()
    assert await _replies(db, scope.conversation_id) == []


async def test_private_reply_requires_current_execution_rights_before_opening_the_answer(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.organization import Organization

    scope, target = await _pair(db)
    await _send(db, scope, target)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=target, context=OWNER
    )
    assert claimed is not None
    await _finish(db, claimed.run)
    organization = await db.get_one(Organization, OWNER.org_id)
    organization.status = "archived"
    organization.archived_at = datetime.now(UTC)
    await db.commit()

    answer = AsyncMock()
    monkeypatch.setattr(service, "_answer", answer)
    await service.reply_for_run(claimed.run.id, OWNER)
    answer.assert_not_awaited()
    assert await _replies(db, scope.conversation_id) == []
