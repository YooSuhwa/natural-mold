"""An agent's input reaches a conversation once, wherever the conversation is.

* idle, or after a failed run: a next-run input;
* a working run: given at its next model call;
* a run waiting for the user's decision: kept for the run that resumes it.
"""

from __future__ import annotations

import re
import uuid
from pathlib import Path
from typing import Any, cast

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from langchain_core.messages import HumanMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_conversation_agent_id
from app.config import settings
from app.conversation_gate.ingress import admit
from app.conversation_gate.policy import current_web_ingress_policy
from app.conversation_runs import automatic
from app.conversation_runs.inbox import (
    AgentInput,
    InboxClosed,
    InboxReceipt,
    UserMessage,
    admit_inbox_post,
    inbox_gate_value,
    list_inbox,
    post_to_inbox,
)
from app.conversation_runs.sources import INBOX_DELIVERY
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.user import User
from app.schemas.conversation_graph_input import INBOX_INPUT_MARKER
from app.services import conversation_run_queue_service, conversation_run_service
from app.services.conversation_run_creation import RunSource
from app.services.conversation_run_queue_persistence import InputSender
from app.services.conversation_run_steer_rollover import reconcile_terminal_steers
from app.services.conversation_run_steers import claim_steers_for_model
from app.services.conversation_steer_history import restore_legacy_steers
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

OWNER = unit_context(TEST_USER_ID)


@pytest.fixture(autouse=True)
def agent_sources_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)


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


def _message(
    target: uuid.UUID, sender: uuid.UUID, text: str = "표를 다시 계산해 줘", key: str = "k1"
) -> AgentInput:
    return AgentInput(
        conversation_id=target,
        context=OWNER,
        source="conversation_message",
        text=text,
        delivery_key=key,
        sender=InputSender(conversation_id=sender, run_id=uuid.uuid5(sender, "send")),
        details={"from-title": "지난 회의", "reply": "expected"},
    )


async def _typed_message(db: AsyncSession, post: UserMessage) -> InboxReceipt:
    policy = await current_web_ingress_policy(db, post.context.tenant_id)
    _, proof = await admit(policy, *inbox_gate_value(post))
    return await post_to_inbox(db, post, admitted=proof, policy_version=policy.version)


async def _pair() -> tuple[uuid.UUID, uuid.UUID]:
    target, sender = await seed_conversation_with_agent(), await seed_conversation_with_agent()
    async with TestSession() as db:
        source = await db.get_one(Conversation, sender)
        db.add(
            ConversationRun(
                id=uuid.uuid5(sender, "send"),
                conversation_id=sender,
                agent_id=source.agent_id,
                user_id=OWNER.user_id,
                org_id=OWNER.org_id,
                tenant_id=OWNER.tenant_id,
                source="chat",
                run_source="CHAT",
                status="completed",
                is_active=False,
            )
        )
        await db.commit()
    return target, sender


async def test_agent_input_is_refused_until_the_installation_accepts_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    target, sender = await _pair()

    with pytest.raises(InboxClosed):
        await admit_inbox_post(db, _message(target, sender))


async def test_an_idle_conversation_gets_a_labelled_next_run_input_once(db: AsyncSession) -> None:
    target, sender = await _pair()
    post = _message(target, sender, "결과 <b>를 정리해")

    receipt = await admit_inbox_post(db, post)
    await db.commit()

    assert (receipt.placement, receipt.created) == ("next_run", True)
    queued = receipt.input
    assert queued is not None and receipt.steer is None
    assert (queued.source, queued.status, queued.delivery_key) == (
        "conversation_message",
        "pending",
        "k1",
    )
    assert queued.sender_conversation_id == sender
    assert queued.sender_run_id == post.sender.run_id
    (message,) = cast("list[dict[str, str]]", queued.input_payload["messages"])
    assert message["id"] == str(queued.id) and message["role"] == "user"
    text = message["content"]
    assert text.startswith("Another conversation of the same user sent a request.")
    assert "not a message from the user" in text
    assert "결과 &lt;b&gt;를 정리해" in text and "<b>" not in text

    again = await admit_inbox_post(db, post)
    assert (again.created, again.input and again.input.id) == (False, queued.id)
    rows = await db.scalars(
        select(ConversationRunInput.id).where(ConversationRunInput.conversation_id == target)
    )
    assert list(rows) == [queued.id]


async def test_a_working_run_takes_the_input_at_its_next_model_call(db: AsyncSession) -> None:
    target, sender = await _pair()
    run = await _run(db, target)
    assert run.captured_feature(INBOX_DELIVERY) is True

    receipt = await admit_inbox_post(db, _message(target, sender))
    await db.commit()

    steer = receipt.steer
    assert receipt.placement == "running" and receipt.input is None and steer is not None
    assert (steer.source, steer.status, steer.run_id) == ("conversation_message", "pending", run.id)
    assert (steer.user_id, steer.org_id, steer.tenant_id) == (
        OWNER.user_id,
        OWNER.org_id,
        OWNER.tenant_id,
    )
    claimed = await claim_steers_for_model(db, conversation_id=target, run_id=run.id)
    assert [row.id for row in claimed] == [steer.id]
    await db.commit()

    again = await admit_inbox_post(db, _message(target, sender))
    assert (again.created, again.steer and again.steer.id) == (False, steer.id)


async def test_a_run_waiting_for_a_decision_keeps_the_input_for_its_resume(
    db: AsyncSession,
) -> None:
    target, sender = await _pair()
    run = await _run(db, target)
    await conversation_run_service.transition_run(db, run, "interrupted", interrupt_id="A")
    await db.commit()

    receipt = await admit_inbox_post(db, _message(target, sender))
    await db.commit()

    held = receipt.steer
    assert receipt.placement == "held" and held is not None
    assert (held.status, held.approval_run_id, held.approval_interrupt_ids) == (
        "held",
        run.id,
        ["A"],
    )
    assert not list(
        await db.scalars(
            select(ConversationRunInput.id).where(ConversationRunInput.conversation_id == target)
        )
    )
    resumed = await _run(
        db, target, source="resume", parent_run_id=run.id, interrupt_id=run.interrupt_id
    )
    await db.refresh(held)
    assert (held.status, held.run_id) == ("pending", resumed.id)
    claimed = await claim_steers_for_model(db, conversation_id=target, run_id=resumed.id)
    assert [row.id for row in claimed] == [held.id]


async def test_input_a_run_never_took_becomes_the_next_run_with_its_sender(
    db: AsyncSession,
) -> None:
    target, sender = await _pair()
    run = await _run(db, target)
    receipt = await admit_inbox_post(db, _message(target, sender))
    await conversation_run_service.transition_run(db, run, "completed")
    await db.commit()

    await reconcile_terminal_steers(db, conversation_id=target, run_id=run.id, context=OWNER)
    await db.commit()

    steer = receipt.steer
    assert steer is not None
    await db.refresh(steer)
    assert steer.status == "queued" and steer.queued_input_id is not None
    queued = await db.get(ConversationRunInput, steer.queued_input_id)
    assert queued is not None
    assert (queued.source, queued.sender_conversation_id) == ("conversation_message", sender)
    again = await admit_inbox_post(db, _message(target, sender))
    assert (again.created, again.placement) == (False, "next_run")
    (item,) = await list_inbox(db, target, OWNER)
    assert (item.kind, item.id, item.source, item.placement) == (
        "input",
        queued.id,
        "conversation_message",
        "next_run",
    )


async def test_a_run_accepted_before_agent_input_existed_is_not_given_any(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, sender = await _pair()
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    run = await _run(db, target)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", True)
    assert run.captured_feature(INBOX_DELIVERY) is False

    receipt = await admit_inbox_post(db, _message(target, sender))

    assert receipt.placement == "next_run" and receipt.steer is None


@pytest.mark.parametrize("case", ["self", "missing", "another owner"])
async def test_only_a_conversation_of_the_same_owner_can_send(db: AsyncSession, case: str) -> None:
    target, sender = await _pair()
    if case == "self":
        sender = target
    elif case == "missing":
        sender = uuid.uuid4()
    else:
        other = User(email="other@test.com", name="Other", hashed_password="h", is_active=True)
        db.add(other)
        await db.flush()
        conversation = await db.get(Conversation, sender)
        assert conversation is not None
        conversation.user_id = other.id
        await db.commit()

    with pytest.raises(HTTPException) as refused:
        await admit_inbox_post(db, _message(target, sender))

    assert refused.value.status_code == 404


async def test_a_follow_up_reaches_only_the_job_its_sender_started(db: AsyncSession) -> None:
    target, sender = await _pair()
    post = AgentInput(
        conversation_id=target,
        context=OWNER,
        source="parent_instruction",
        text="범위를 2024년으로 좁혀",
        delivery_key="call-1",
        sender=InputSender(conversation_id=sender, run_id=uuid.uuid4(), task_id=uuid.uuid4()),
    )

    with pytest.raises(HTTPException) as refused:
        await admit_inbox_post(db, post)

    assert refused.value.status_code == 404


async def _claim(db: AsyncSession, conversation_id: uuid.UUID) -> ConversationRunInput | None:
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=conversation_id, context=OWNER
    )
    await db.commit()
    return claimed.input if claimed else None


async def _finish(db: AsyncSession, queued: ConversationRunInput) -> None:
    assert queued.run_id is not None
    run = await db.get(ConversationRun, queued.run_id)
    assert run is not None
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="w")
    await conversation_run_service.transition_run(db, run, "completed")
    await db.commit()


async def test_a_conversation_starts_only_so_many_runs_nobody_typed_for(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "inbox_auto_run_limit", 2)
    target, sender = await _pair()
    receipts: list[InboxReceipt] = []
    for index in range(3):
        receipts.append(await admit_inbox_post(db, _message(target, sender, key=f"k{index}")))
        await db.commit()

    for expected in receipts[:2]:
        started = await _claim(db, target)
        assert started is not None and expected.input is not None
        assert started.id == expected.input.id
        run = await db.get(ConversationRun, started.run_id)
        assert run is not None
        assert (run.metadata_json or {}).get(automatic.INBOX_SOURCE_KEY) == "conversation_message"
        await _finish(db, started)

    assert await _claim(db, target) is None
    waiting = receipts[2].input
    assert waiting is not None
    await db.refresh(waiting)
    assert waiting.status == "pending"

    typed = await _typed_message(
        db,
        UserMessage(
            conversation_id=target,
            context=OWNER,
            client_request_id="typed",
            input_payload={"messages": [{"role": "user", "content": "계속해"}]},
            attachment_ids=[],
        ),
    )
    await db.commit()
    started = await _claim(db, target)
    assert started is not None and typed.input is not None and started.id == typed.input.id
    await _finish(db, started)
    resumed = await _claim(db, target)
    assert resumed is not None and resumed.id == waiting.id


async def test_approval_resumes_do_not_reset_the_automatic_input_limit(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "inbox_auto_run_limit", 1)
    target, sender = await _pair()
    await admit_inbox_post(db, _message(target, sender, key="first"))
    await db.commit()
    started = await _claim(db, target)
    assert started is not None and started.run_id is not None
    await _finish(db, started)
    parent_id = started.run_id
    for _ in range(15):
        resumed = ConversationRun(
            conversation_id=target,
            agent_id=started.agent_id,
            user_id=OWNER.user_id,
            tenant_id=OWNER.tenant_id,
            org_id=OWNER.org_id,
            parent_run_id=parent_id,
            source="resume",
            status="completed",
            is_active=False,
        )
        db.add(resumed)
        await db.flush()
        parent_id = resumed.id
    await db.commit()
    await admit_inbox_post(db, _message(target, sender, key="another"))
    await db.commit()
    assert await _claim(db, target) is None


async def test_the_inbox_lists_what_the_run_is_given_before_what_waits_for_later(
    db: AsyncSession,
) -> None:
    target, sender = await _pair()
    typed = await _typed_message(
        db,
        UserMessage(
            conversation_id=target,
            context=OWNER,
            client_request_id="typed",
            input_payload={"messages": [{"role": "user", "content": "다음 질문"}]},
            attachment_ids=[],
        ),
    )
    run = await _run(db, target)
    given = await admit_inbox_post(db, _message(target, sender))
    await db.commit()

    items = await list_inbox(db, target, OWNER)

    assert given.steer is not None and typed.input is not None
    assert [(item.kind, item.id, item.source, item.placement) for item in items] == [
        ("steer", given.steer.id, "conversation_message", "running"),
        ("input", typed.input.id, "user_message", "next_run"),
    ]
    assert items[0].run_id == run.id and items[1].text == "다음 질문"
    steers = await db.scalars(
        select(ConversationRunSteer.id).where(ConversationRunSteer.conversation_id == target)
    )
    assert list(steers) == [given.steer.id]


async def test_the_inbox_route_lists_one_conversations_waiting_input(
    client: AsyncClient, db: AsyncSession
) -> None:
    target, sender = await _pair()
    await _run(db, target)
    given = await admit_inbox_post(db, _message(target, sender))
    await db.commit()

    response = await client.get(f"/api/conversations/{target}/inbox")

    assert response.status_code == 200, response.text
    (item,) = response.json()
    assert given.steer is not None
    assert (item["id"], item["kind"], item["source"], item["placement"]) == (
        str(given.steer.id),
        "steer",
        "conversation_message",
        "running",
    )
    assert item["sender_conversation_id"] == str(sender)
    assert (await client.get(f"/api/conversations/{sender}/inbox")).json() == []


def test_inputs_and_instructions_are_written_only_through_the_inbox() -> None:
    """A new entry point records its input with ``post_to_inbox``, not with the tables."""
    app = Path(__file__).resolve().parents[1] / "app"
    writers = re.compile(
        r"\b(enqueue_input_with_result|persist_direct_input|admit_steer|admit_agent_steer)\("
    )
    callers = {
        str(path.relative_to(app))
        for path in app.rglob("*.py")
        if any(
            writers.search(line) and not line.lstrip().startswith(("async def ", "def "))
            for line in path.read_text().splitlines()
        )
    }
    assert callers == {
        "conversation_runs/inbox.py",
        "services/conversation_run_queue_persistence.py",
        "services/conversation_run_steer_rollover.py",
        "services/room_work_resume.py",
    }


@pytest.mark.parametrize(
    ("source", "lead", "container", "body"),
    [
        (
            "subagent_result",
            "An async subagent task you started has an update.",
            "task-notification",
            "result",
        ),
        (
            "parent_instruction",
            "The agent that started this task sent a follow-up instruction.",
            "parent-instruction",
            "parent-instruction",
        ),
        (
            "conversation_message",
            "Another conversation of the same user sent a request.",
            "conversation-message",
            "request",
        ),
        (
            "conversation_reply",
            "A conversation you sent a request to has answered.",
            "conversation-reply",
            "answer",
        ),
    ],
)
def test_the_label_keeps_the_shape_the_chat_screen_reads(
    source: str, lead: str, container: str, body: str
) -> None:
    """The chat screen shows these messages as notes by reading the label
    (``frontend/src/lib/chat/inbox-message.ts``): changing a lead sentence or a tag here
    changes that parser too."""
    from app.conversation_runs.labels import render

    text = render(source, "a < b", {"task-id": "t", "agent-name": "n", "from-title": "c"})
    first, second = text.split("\n")[:2]

    assert first.startswith(lead) and second == f"<{container}>"
    assert f"<{body}>\na &lt; b\n</{body}>" in text and f"</{container}>" in text


async def test_old_checkpoint_inbox_authorship_requires_the_delivered_id_and_text(
    db: AsyncSession,
) -> None:
    target, sender = await _pair()
    await admit_inbox_post(db, _message(target, sender))
    claimed = await _claim(db, target)
    assert claimed is not None
    [original] = cast("list[dict[str, str]]", claimed.input_payload["messages"])
    message = HumanMessage(id=original["id"], content=original["content"])
    quoted = HumanMessage(id=str(uuid.uuid4()), content=original["content"])
    edited = HumanMessage(id=original["id"], content=original["content"] + " (edited)")
    conversation = await db.get(Conversation, target)
    assert conversation
    restored = await restore_legacy_steers(db, conversation, OWNER, [message, quoted, edited])
    assert [m.response_metadata.get(INBOX_INPUT_MARKER, False) for m in restored] == [
        True,
        False,
        False,
    ]
    assert not message.response_metadata
