"""A request sent to another conversation, and the one reply it gets.

The request is never the user's approval, reaches only a conversation of the same owner
with the same agent, and cannot keep two conversations running each other.
"""

from __future__ import annotations

import uuid
from typing import Any, cast
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.deep_agent_factory import _child_tools
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.runtime_policy import (
    RuntimePolicyV1,
    canonical_runtime_policy_json,
    runtime_policy_to_json,
)
from app.authz.conversation_scope import require_conversation_agent_id
from app.config import settings
from app.conversation_messages import ConversationMessageTool, service
from app.conversation_messages.service import MAX_SENDS_PER_RUN, SendRefused, SendScope
from app.conversation_messages.tools import (
    SEND_TO_CONVERSATION,
    build_send_tool,
    send_tools_for_run,
)
from app.conversation_runs.automatic import INBOX_SOURCE_KEY
from app.conversation_runs.inbox import InboxReceipt
from app.feature_settings import CONVERSATION_MESSAGES_RECEIVE
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.user import User
from app.services import conversation_run_queue_service, conversation_run_service
from app.services.chat_resource_context import UNTITLED_CONVERSATION
from app.services.conversation_run_creation import RunSource
from app.tools.risk import ToolRiskLevel, get_tool_risk
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.feature_setting_helpers import company_default_on
from tests.integration._seed import seed_conversation_with_agent
from tests.test_tool_connection_wait_queue_p8 import _enqueue as _enqueue_waiting
from tests.test_tool_connection_wait_queue_p8 import _hold

OWNER = unit_context(TEST_USER_ID)
ANSWER = "리서치를 추가하고 페이지를 고쳤습니다."


@pytest.fixture(autouse=True)
def messages_on(monkeypatch: pytest.MonkeyPatch) -> AsyncMock:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    company_default_on(monkeypatch, "chat.conversation_messages")
    monkeypatch.setattr("app.approvals.api_runs.final_answer", AsyncMock(return_value=ANSWER))
    monkeypatch.setattr(
        "app.services.chat.secrets.collect_conversation_secret_values",
        AsyncMock(return_value=set()),
    )
    dispatch = AsyncMock(return_value=None)
    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.dispatch_next_for_conversation", dispatch
    )
    return dispatch


async def _sibling(db: AsyncSession, conversation_id: uuid.UUID, title: str) -> uuid.UUID:
    """Another conversation of the same owner with the same agent."""
    first = await db.get(Conversation, conversation_id)
    assert first is not None
    other = Conversation(
        agent_id=first.agent_id,
        user_id=first.user_id,
        org_id=first.org_id,
        tenant_id=first.tenant_id,
        agent_name_snapshot=first.agent_name_snapshot,
        title=title,
        last_activity_at=first.last_activity_at,
    )
    db.add(other)
    await db.commit()
    return other.id


async def _run(
    db: AsyncSession, conversation_id: uuid.UUID, *, source: RunSource = "chat", **more: Any
) -> ConversationRun:
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=OWNER,
        source=source,
        input_preview="request",
        **more,
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="w")
    await db.commit()
    return run


async def _pair(db: AsyncSession) -> tuple[SendScope, uuid.UUID]:
    """A working sender conversation and an idle earlier conversation with the same agent."""
    sender = await seed_conversation_with_agent(conv_title="오늘 대화")
    owner = await db.get(User, TEST_USER_ID)
    assert owner is not None
    owner.preferences = {CONVERSATION_MESSAGES_RECEIVE: True}
    target = await _sibling(db, sender, "지난 세션")
    run = await _run(db, sender)
    assert run.agent_id is not None
    return SendScope(OWNER, run.agent_id, sender, run.id), target


async def _send(
    db: AsyncSession, scope: SendScope, target: uuid.UUID, *, call: str = "call-1", **more: Any
) -> InboxReceipt:
    receipt, _title = await service.send(
        db,
        scope,
        target,
        "MDA 리서치를 추가해 HTML을 업데이트해 줘",
        expect_reply=more.pop("expect_reply", True),
        tool_call_id=call,
    )
    await db.commit()
    return receipt


async def _finish(db: AsyncSession, run: ConversationRun, status: str = "completed") -> None:
    if run.status == "queued":
        await conversation_run_service.transition_run(db, run, "running", worker_instance_id="w")
    await conversation_run_service.transition_run(db, run, status)  # type: ignore[arg-type]
    await db.commit()


async def _replies(
    db: AsyncSession, conversation_id: uuid.UUID
) -> list[ConversationRunInput | ConversationRunSteer]:
    inputs = await db.scalars(
        select(ConversationRunInput).where(
            ConversationRunInput.conversation_id == conversation_id,
            ConversationRunInput.source == "conversation_reply",
        )
    )
    steers = await db.scalars(
        select(ConversationRunSteer).where(
            ConversationRunSteer.conversation_id == conversation_id,
            ConversationRunSteer.source == "conversation_reply",
        )
    )
    return [*inputs, *steers]


async def test_a_request_starts_the_other_conversation_and_its_answer_comes_back_once(
    db: AsyncSession, messages_on: AsyncMock
) -> None:
    scope, target = await _pair(db)

    receipt = await _send(db, scope, target)
    await service.after_send(target, receipt)

    queued = receipt.queued
    assert (receipt.placement, queued.source, queued.reply_state) == (
        "next_run",
        "conversation_message",
        "expected",
    )
    assert (queued.sender_conversation_id, queued.sender_run_id) == (
        scope.conversation_id,
        scope.run_id,
    )
    text = cast("list[dict[str, str]]", queued.input_payload["messages"])[0]["content"]
    assert text.startswith("Another conversation of the same user sent a request.")
    assert f"<from-title>{UNTITLED_CONVERSATION}</from-title>" in text and "MDA 리서치" in text
    assert "still needs the approvals" in text and "sent back to that conversation once" in text
    messages_on.assert_awaited_once_with(target)
    sent = (
        await db.scalars(select(AuditEvent).where(AuditEvent.action == service.SEND_ACTION))
    ).all()
    assert [(event.event_metadata or {})["target_conversation_id"] for event in sent] == [
        str(target)
    ]

    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=target, context=OWNER
    )
    await db.commit()
    assert claimed is not None and claimed.input.id == queued.id
    assert (claimed.run.metadata_json or {})[INBOX_SOURCE_KEY] == "conversation_message"
    await _finish(db, claimed.run)

    await service.reply_for_run(claimed.run.id, OWNER)
    await service.reply_for_run(claimed.run.id, OWNER)

    (reply,) = await _replies(db, scope.conversation_id)
    assert isinstance(reply, ConversationRunSteer)
    assert (reply.run_id, reply.sender_conversation_id, reply.sender_run_id) == (
        scope.run_id,
        target,
        claimed.run.id,
    )
    assert reply.text.startswith("A conversation you sent a request to has answered.")
    assert ANSWER in reply.text and "<status>success</status>" in reply.text
    assert "Do not send another request in response to it." in reply.text
    assert reply.reply_state is None
    await db.refresh(queued)
    assert queued.reply_state == "sent"
    replied = (
        await db.scalars(select(AuditEvent).where(AuditEvent.action == service.REPLY_ACTION))
    ).all()
    assert len(replied) == 1


async def test_send_returns_only_a_title_safe_for_another_conversation(db: AsyncSession) -> None:
    scope, target = await _pair(db)
    room = await db.get(Conversation, target)
    assert room is not None
    room.title = None
    await db.commit()
    _, title = await service.send(
        db, scope, target, "request", expect_reply=False, tool_call_id="1"
    )
    assert title == ""
    await db.commit()
    room.title = "Protected title"
    await db.commit()
    await _run(db, target)
    _, title = await service.send(
        db, scope, target, "request", expect_reply=False, tool_call_id="2"
    )
    assert title == UNTITLED_CONVERSATION


@pytest.mark.parametrize("state", ["working", "waiting"])
async def test_a_busy_conversation_takes_the_request_without_a_second_run(
    db: AsyncSession, state: str
) -> None:
    scope, target = await _pair(db)
    busy = await _run(db, target)
    if state == "waiting":
        await conversation_run_service.transition_run(db, busy, "interrupted", interrupt_id="A")
        await db.commit()

    receipt = await _send(db, scope, target)

    given = receipt.given
    assert receipt.placement == ("running" if state == "working" else "held")
    assert (given.run_id, given.reply_state) == (busy.id, "expected")
    if state == "working":
        given.status, given.applied_at = "applied", busy.started_at
        await db.commit()
        await _finish(db, busy)
        await service.reply_for_run(busy.id, OWNER)
        assert len(await _replies(db, scope.conversation_id)) == 1
    else:
        runs = await db.scalars(
            select(ConversationRun.id).where(ConversationRun.conversation_id == target)
        )
        assert list(runs) == [busy.id]
        assert (given.status, given.approval_interrupt_ids) == ("held", ["A"])


@pytest.mark.parametrize("case", ["self", "missing", "another agent", "another owner"])
async def test_a_request_reaches_only_a_conversation_the_agent_can_find(
    db: AsyncSession, case: str
) -> None:
    scope, target = await _pair(db)
    if case == "self":
        target = scope.conversation_id
    elif case == "missing":
        target = uuid.uuid4()
    elif case == "another agent":
        target = await seed_conversation_with_agent(conv_title="다른 에이전트")
    else:
        other = User(email="other@test.com", name="Other", hashed_password="h", is_active=True)
        db.add(other)
        await db.flush()
        conversation = await db.get(Conversation, target)
        assert conversation is not None
        conversation.user_id = other.id
        await db.commit()

    with pytest.raises(SendRefused, match="No such conversation"):
        await _send(db, scope, target)

    assert not list(await db.scalars(select(ConversationRunInput.id)))


async def test_the_user_can_turn_requests_from_other_conversations_off(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    scope, target = await _pair(db)
    owner = await db.get(User, TEST_USER_ID)
    assert owner is not None
    owner.preferences = {CONVERSATION_MESSAGES_RECEIVE: False}
    await db.commit()

    with pytest.raises(SendRefused, match="turned off requests from other conversations"):
        await _send(db, scope, target)

    owner.preferences = {}
    await db.commit()
    with pytest.raises(SendRefused):
        await _send(db, scope, target)
    owner.preferences = {CONVERSATION_MESSAGES_RECEIVE: True}
    await db.commit()
    assert (await _send(db, scope, target)).created is True
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    with pytest.raises(SendRefused, match="turned off"):
        await _send(db, scope, target, call="call-2")


async def test_a_run_nobody_typed_for_cannot_send_requests_on(db: AsyncSession) -> None:
    scope, target = await _pair(db)
    receipt = await _send(db, scope, target)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=target, context=OWNER
    )
    await db.commit()
    assert claimed is not None and claimed.input.id == receipt.queued.id
    assert claimed.run.agent_id is not None
    automatic = SendScope(OWNER, claimed.run.agent_id, target, claimed.run.id)

    with pytest.raises(SendRefused, match="cannot send requests"):
        await _send(db, automatic, scope.conversation_id)


async def test_resuming_an_approval_does_not_let_such_a_run_send(db: AsyncSession) -> None:
    scope, target = await _pair(db)
    await _send(db, scope, target)
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=target, context=OWNER
    )
    await db.commit()
    assert claimed is not None
    await conversation_run_service.transition_run(
        db, claimed.run, "running", worker_instance_id="w"
    )
    await conversation_run_service.transition_run(db, claimed.run, "interrupted", interrupt_id="A")
    await db.commit()
    resumed = await _run(
        db, target, source="resume", parent_run_id=claimed.run.id, interrupt_id="A"
    )
    assert resumed.agent_id is not None and INBOX_SOURCE_KEY not in (resumed.metadata_json or {})

    with pytest.raises(SendRefused, match="cannot send requests"):
        await _send(
            db, SendScope(OWNER, resumed.agent_id, target, resumed.id), scope.conversation_id
        )


async def test_one_run_answers_every_conversation_that_asked_it(db: AsyncSession) -> None:
    first, target = await _pair(db)
    other_sender = await _sibling(db, target, "또 다른 대화")
    other_run = await _run(db, other_sender)
    assert other_run.agent_id is not None
    second = SendScope(OWNER, other_run.agent_id, other_sender, other_run.id)
    busy = await _run(db, target)
    for scope in (first, second):
        receipt = await _send(db, scope, target)
        receipt.given.status, receipt.given.applied_at = "applied", busy.started_at
    await db.commit()
    await _finish(db, busy)

    await service.reply_for_run(busy.id, OWNER)

    assert len(await _replies(db, first.conversation_id)) == 1
    assert len(await _replies(db, second.conversation_id)) == 1


async def test_a_run_sends_only_a_few_requests(db: AsyncSession) -> None:
    scope, target = await _pair(db)
    others = [await _sibling(db, target, f"세션 {index}") for index in range(MAX_SENDS_PER_RUN)]
    for index, other in enumerate(others):
        await _send(db, scope, other, call=f"call-{index}")
    again = await _send(db, scope, others[0], call="call-0")
    assert again.created is False

    with pytest.raises(SendRefused, match="limit"):
        await _send(db, scope, target, call="call-9")


@pytest.mark.parametrize("ended", ["failed", "no reply"])
async def test_a_request_is_answered_as_it_ended_or_not_at_all(
    db: AsyncSession, ended: str
) -> None:
    scope, target = await _pair(db)
    receipt = await _send(db, scope, target, expect_reply=ended != "no reply")
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=target, context=OWNER
    )
    await db.commit()
    assert claimed is not None
    await _finish(db, claimed.run, "failed" if ended == "failed" else "completed")

    await service.reply_for_run(claimed.run.id, OWNER)

    replies = await _replies(db, scope.conversation_id)
    if ended == "failed":
        (reply,) = replies
        assert isinstance(reply, ConversationRunSteer)
        assert "<status>error</status>" in reply.text and ANSWER not in reply.text
    else:
        assert replies == [] and receipt.queued.reply_state is None
        text = cast("list[dict[str, str]]", receipt.queued.input_payload["messages"])[0]
        assert "No reply is sent back to that conversation." in text["content"]


async def test_the_tool_is_connected_by_the_agents_editor_and_kept_from_subagents(
    db: AsyncSession,
) -> None:
    scope, _target = await _pair(db)
    cfg = AgentConfig(
        provider="openai",
        model_name="m",
        api_key="k",
        base_url=None,
        system_prompt="s",
        tools_config=[],
        thread_id=str(scope.conversation_id),
        org_context=OWNER,
        user_id=str(OWNER.user_id),
        agent_id=str(scope.agent_id),
    )
    assert send_tools_for_run(cfg, str(scope.run_id)) == []
    cfg.conversation_messages = True
    (tool,) = send_tools_for_run(cfg, str(scope.run_id))
    assert tool.name == SEND_TO_CONVERSATION and isinstance(tool, ConversationMessageTool)
    assert get_tool_risk(tool).risk_level == ToolRiskLevel.WRITE_INTERNAL
    assert _child_tools([tool]) == []
    assert send_tools_for_run(cfg, None) == []

    answer = await tool.coroutine(  # type: ignore[misc]
        conversation_id="not-an-id", message="x", tool_call_id="c1"
    )
    assert "not a conversation id" in answer


async def test_a_request_held_by_a_connection_wait_is_not_said_to_start_now(
    db: AsyncSession,
) -> None:
    """D11: while a connection wait holds the other conversation's queue, a request sent
    there stays queued behind it, so the sending agent is told it waits for the
    connection. Once nothing holds the queue it is told the work starts now."""
    scope, target = await _pair(db)
    waiting = await _enqueue_waiting(db, target, "needs a connection")
    wait = await _hold(db, waiting)
    tool = build_send_tool(scope)

    held = await tool.coroutine(  # type: ignore[misc]
        conversation_id=str(target), message="please update the page", tool_call_id="held"
    )
    wait.status = "canceled"
    await db.commit()
    free = await tool.coroutine(  # type: ignore[misc]
        conversation_id=str(target), message="please update the page", tool_call_id="free"
    )

    assert "It starts working on it now." not in held
    assert "waiting for a tool connection" in held
    assert "It starts working on it now." in free


def test_a_stored_policy_keeps_its_canonical_form() -> None:
    plain = RuntimePolicyV1.model_validate({"version": 1})
    off = RuntimePolicyV1.model_validate({"version": 1, "reference": {"past_conversations": False}})
    on = RuntimePolicyV1.model_validate(
        {"version": 1, "reference": {"conversation_messages": True}}
    )

    assert plain.conversation_messages is False and "reference" not in runtime_policy_to_json(plain)
    assert runtime_policy_to_json(off)["reference"] == {"past_conversations": False}
    assert '"reference":{"past_conversations":false}' in canonical_runtime_policy_json(off)
    assert on.conversation_messages is True and on.past_conversations is True
    assert runtime_policy_to_json(on)["reference"] == {"conversation_messages": True}
