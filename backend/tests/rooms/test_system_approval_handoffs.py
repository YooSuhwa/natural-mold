"""Resolve stored approval and notification IDs at the boundary that uses them."""

from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import inbox, room_waits, service
from app.authz.notification_queries import list_notifications, unread_count
from app.authz.notifications import Target, notify
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.runtime import runtime_authz
from app.models.conversation import ROOM_SOURCE
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.notification import Notification
from app.models.room_work_execution import RoomAssignmentRun
from tests.authz.e01_support import OTHER_USER_ID
from tests.authz.g03_support import resume_runs
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.room_execution_fixture import (
    APPROVAL_PAYLOAD,
    ExecutionRows,
    next_room_attempt,
    seed_unit_room_execution,
)
from tests.test_approval_inbox import APPROVE, _request


@pytest.mark.parametrize("channel", ["decision", "expiry", "reminder"])
async def test_scheduler_and_decider_refuse_unbound_room_request(
    db: AsyncSession, client: AsyncClient, channel: str
) -> None:
    conversation, request = await _request(db, source="CHAT")
    conversation.source = ROOM_SOURCE
    request.expires_at = service.now() + timedelta(minutes=-1 if channel == "expiry" else 1)
    await db.commit()

    if channel == "decision":
        response = await client.post(f"/api/approvals/{request.id}/decision", json=APPROVE)
        assert response.status_code == 404
    elif channel == "expiry":
        assert await inbox.expire_due() == 1
    else:
        assert await inbox.notify_expiring() == 0

    await db.refresh(request)
    assert request.resumed_run_id is None
    assert not request.decisions
    assert await resume_runs(db, conversation) == []
    assert (
        await db.scalar(select(Notification.id).where(Notification.target_id == request.id)) is None
    )
    if channel == "expiry":
        assert request.status != "pending"


async def test_unmarked_stored_notice_cannot_expose_room_approval_or_affect_pagination(
    db: AsyncSession,
) -> None:
    context = unit_context(TEST_USER_ID)
    _, personal = await _request(db, source="CHAT")
    room_conversation, formerly_personal = await _request(db, source="CHAT")

    async def publish(target: Target) -> list[Notification]:
        return await notify(
            db,
            kind="approval.requested",
            recipients=[context.user_id],
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            target=target,
            payload={"source": "chat"},
            link="/approvals",
        )

    old_target = Target("approval_request", formerly_personal.id, "Former personal target")
    [permitted] = await publish(Target("approval_request", personal.id, "Ordinary approval"))
    [newest] = await publish(old_target)
    newest.created_at = permitted.created_at + timedelta(seconds=1)
    await db.commit()
    assert newest.target_type == "approval_request" and newest.id != formerly_personal.id

    room_conversation.source = ROOM_SOURCE
    await db.commit()

    page = await list_notifications(db, runtime_authz(), context, cursor=None, limit=1, unread=True)
    assert [item.id for item in page.items] == [permitted.id]
    assert not page.has_more and page.next_cursor is None
    counts = await unread_count(db, context)
    assert counts.total == 1 and counts.by_org == {str(context.org_id): 1}
    assert await publish(old_target) == []


@pytest.mark.parametrize("channel", ["decision", "expiry"])
async def test_stale_room_approval_never_answers_the_next_attempt_on_the_same_thread(
    db: AsyncSession, client: AsyncClient, channel: str
) -> None:
    old = await seed_unit_room_execution(db, waiting_approval=True)
    current = await next_room_attempt(db, old, waiting_approval=True)
    stale, pending = old.approval, current.approval
    assert stale is not None and pending is not None
    assert stale.conversation_id == pending.conversation_id
    assert (stale.interrupt_id, stale.args_digest) == (pending.interrupt_id, pending.args_digest)
    assert stale.run_id != pending.run_id
    assert stale.room_assignment_id != pending.room_assignment_id
    if channel == "expiry":
        stale.expires_at = service.now() - timedelta(seconds=1)
    await db.commit()

    listed = await client.get("/api/approvals", params={"status": "pending"})
    assert listed.status_code == 200
    assert [item["id"] for item in listed.json()["items"]] == [str(pending.id)]
    if channel == "decision":
        body = {"decisions": [{"type": "reject"} for _ in stale.actions]}
        result = await client.post(f"/api/approvals/{stale.id}/decision", json=body)
        assert result.status_code == 404
    else:
        assert await inbox.expire_due() == 1

    await db.refresh(pending)
    await db.refresh(stale)
    assert not stale.decisions and stale.resumed_run_id is None
    if channel == "expiry":
        assert stale.status == "canceled"
    assert pending.status == "pending" and pending.resumed_run_id is None
    await db.refresh(current.assignment)
    assert (current.assignment.status, current.assignment.wait_reason) == ("waiting", "approval")
    assert await resume_runs(db, current.conversation) == []
    assert (await client.get("/api/approvals/pending-count")).json() == {"count": 1}


async def test_room_notification_checks_each_recipient_and_rechecks_on_read(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    request = rows.approval
    assert request is not None
    target = Target("approval_request", request.id, "Synthetic tool")
    ctx = rows.actor

    async def publish() -> list[Notification]:
        # The transport neither vouches for the Room provenance nor selects the decider.
        return await notify(
            db,
            kind="approval.expiring",
            recipients=[OTHER_USER_ID, ctx.user_id],
            tenant_id=ctx.tenant_id,
            org_id=ctx.org_id,
            target=target,
            payload={"source": "chat"},
            link="/approvals",
        )

    [sent] = await publish()
    assert (sent.target_id, sent.user_id) == (request.id, ctx.user_id)
    await db.commit()
    permitted = await list_notifications(
        db, runtime_authz(), ctx, cursor=None, limit=1, unread=True
    )
    [item] = permitted.items
    assert item.id == sent.id
    assert item.link is not None and str(rows.room.id) in item.link
    assert str(rows.conversation.id) not in item.model_dump_json()
    assert str(rows.run.id) not in item.model_dump_json()
    assert (await unread_count(db, unit_context(OTHER_USER_ID))).total == 0

    rows.period.ended_at = service.now()
    await db.commit()
    assert await publish() == []
    hidden = await list_notifications(db, runtime_authz(), ctx, cursor=None, limit=1, unread=True)
    assert hidden.items == [] and hidden.next_cursor is None
    count = await unread_count(db, ctx)
    assert count.total == 0 and count.by_org.get(str(ctx.org_id), 0) == 0


async def _mapped_child(
    db: AsyncSession,
    rows: ExecutionRows,
    parent: ConversationRun,
    number: int,
    *,
    interrupt_id: str,
    metadata_interrupt_id: str,
    source: str = "resume",
    interrupted: bool = False,
) -> ConversationRun:
    child = ConversationRun(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        user_id=rows.actor.user_id,
        agent_id=rows.agent.id,
        conversation_id=rows.conversation.id,
        parent_run_id=parent.id,
        source=source,
        status="interrupted" if interrupted else "queued",
        is_active=not interrupted,
        interrupt_id=interrupt_id,
        metadata_json={"resumed_interrupt_ids": [metadata_interrupt_id]},
    )
    db.add(child)
    await db.flush()
    received = ConversationRunInput(
        conversation_id=child.conversation_id,
        agent_id=child.agent_id,
        user_id=child.user_id,
        run_id=child.id,
        source="resume",
        client_request_id=f"command:{child.id}",
        position=number,
        status="claimed",
        input_payload={},
    )
    db.add(received)
    await db.flush()
    db.add(
        RoomAssignmentRun(
            tenant_id=rows.actor.tenant_id,
            org_id=rows.actor.org_id,
            room_id=rows.room.id,
            request_id=rows.request.id,
            task_id=rows.task.id,
            assignment_id=rows.assignment.id,
            binding_id=rows.binding.id,
            conversation_id=rows.conversation.id,
            run_id=child.id,
            parent_run_id=parent.id,
            request_run_number=number,
            input_id=received.id,
        )
    )
    await db.flush()
    return child


@pytest.mark.parametrize("substitution", ["attempt", "parent", "interrupt", "metadata", "source"])
async def test_resume_link_consumes_the_decision_only_for_its_exact_child(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, substitution: str
) -> None:
    old = await seed_unit_room_execution(db, waiting_approval=True)
    rows = await next_room_attempt(db, old, waiting_approval=True)
    request = rows.approval
    assert request is not None
    await db.commit()

    async def checkpoint(
        session: AsyncSession, run: ConversationRun, context: RoomExecutionContext
    ) -> list[service.PendingInterrupt]:
        assert session is db
        assert (run.id, context.run_id, context.conversation_id) == (
            request.run_id,
            rows.run.id,
            rows.conversation.id,
        )
        assert (context.user_id, context.approval_id, context.assignment_id) == (
            rows.actor.user_id,
            request.id,
            rows.assignment.id,
        )
        return [service.PendingInterrupt(request.interrupt_id, APPROVAL_PAYLOAD)]

    monkeypatch.setattr("app.approvals.room_recording.room_checkpoint_interrupts", checkpoint)
    await room_waits.decide_room_approval(
        db, request, decisions=[{"type": "reject"}], actor=rows.actor
    )
    await db.commit()
    saved = await room_waits.load_room_resume(db, rows.assignment.id)
    assert saved is not None
    assert saved[0].id == request.id and saved[1].responses is not None
    [answer] = saved[1].responses
    assert answer.interrupt_id == request.interrupt_id
    assert answer.response == {"decisions": [{"type": "reject"}]}
    encrypted = request.room_resume_encrypted
    assert encrypted

    target = old if substitution == "attempt" else rows
    parent = target.run
    if substitution == "parent":
        parent = await _mapped_child(
            db,
            target,
            parent,
            3,
            interrupt_id=request.interrupt_id,
            metadata_interrupt_id=request.interrupt_id,
            interrupted=True,
        )
    wrong = await _mapped_child(
        db,
        target,
        parent,
        4,
        interrupt_id="other-interrupt" if substitution == "interrupt" else request.interrupt_id,
        metadata_interrupt_id="unrelated" if substitution == "metadata" else request.interrupt_id,
        source="chat" if substitution == "source" else "resume",
    )
    with pytest.raises(inbox.InboxError) as refused:
        await room_waits.link_room_resume(db, request.id, wrong.id)
    assert refused.value.code == "approval_stale"
    await db.refresh(request)
    assert request.resumed_run_id is None and request.room_resume_encrypted == encrypted

    wrong.status, wrong.is_active = "canceled", False
    await db.flush()
    child = await _mapped_child(
        db,
        rows,
        rows.run,
        5,
        interrupt_id=request.interrupt_id,
        metadata_interrupt_id=request.interrupt_id,
    )
    await room_waits.link_room_resume(db, request.id, child.id)
    child.status, child.is_active, child.interrupt_id = "interrupted", False, "later-interrupt"
    await db.flush()
    await room_waits.link_room_resume(db, request.id, child.id)
    await db.refresh(request)
    assert request.resumed_run_id == child.id and request.room_resume_encrypted is None
