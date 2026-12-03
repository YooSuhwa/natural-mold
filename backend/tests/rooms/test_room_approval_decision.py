"""Exercise the inbox route against a physically stamped graph and deferred room decision."""

from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.types import Command
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import inbox, room_waits, service
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.fake import FakeAuthz
from app.authz.service import AuthzService
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.audit_event import AuditEvent
from app.models.conversation_run import ConversationRun
from app.models.organization import Tenant
from app.services.conversation_resume_validation import build_resume_payload
from tests.rooms.room_execution_fixture import (
    APPROVAL_PAYLOAD,
    ExecutionRows,
    seed_unit_room_execution,
)
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask


async def _pause(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, *, parallel: bool = False
) -> tuple[ExecutionRows, PausedChat, Any]:
    await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    approval = rows.approval
    assert approval is not None
    saver = InMemorySaver()
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    chat = PausedChat(db, rows.run, rows.conversation, rows.actor, saver)
    nodes = {"review": ask(APPROVAL_PAYLOAD)}
    if parallel:
        nodes["separate"] = ask({"type": "ask_user", "question": "synthetic question"})
    graph = chat.graph(**nodes)
    out = await graph.ainvoke({"answers": []}, chat.config())
    observed = out["__interrupt__"]
    approval.interrupt_id = next(i.id for i in observed if i.value == APPROVAL_PAYLOAD)
    rows.run.interrupt_id = observed[-1].id
    if parallel:
        question = next(i for i in observed if i.id != approval.interrupt_id)
        rows.run.interrupt_id = question.id
        rows.assignment.wait_reason = "question"
    rows.run.metadata_json = {"room_interrupts": {i.id: True for i in observed}}
    await db.commit()
    return rows, chat, graph


async def test_decision_routes_only_to_the_reviewed_cell(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, chat, graph = await _pause(db, monkeypatch, parallel=True)
    approval = rows.approval
    assert approval is not None
    url = f"/api/approvals/{approval.id}/decision"
    rejected = await client.post(
        url, json={"decisions": [{"type": "reject", "message": "private"}]}
    )
    assert rejected.status_code == 422 and "private" not in rejected.text
    reply = await client.post(url, json={"decisions": [{"type": "reject"}]})
    assert reply.status_code == 200, reply.text
    card = reply.json()
    assert card["status"] == "rejected" and card["assignment_id"] == str(rows.assignment.id)
    assert card["conversation_id"] is None and str(rows.run.id) not in reply.text
    again = await client.post(url, json={"decisions": [{"type": "reject"}]})
    assert again.status_code == 409
    await db.refresh(approval)
    await db.refresh(rows.assignment)
    assert approval.decision_no == 1 and approval.resumed_run_id is None
    assert rows.assignment.status == "queued" and rows.assignment.queue_priority == 1
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1
    loaded = await room_waits.load_room_resume(db, rows.assignment.id)
    assert loaded is not None
    resume = build_resume_payload(loaded[1])
    assert resume.input_payload == {approval.interrupt_id: {"decisions": [{"type": "reject"}]}}
    result = await graph.ainvoke(Command(resume=resume.input_payload), chat.config())
    [remaining] = result["__interrupt__"]
    assert remaining.value.get("type") == "ask_user" and remaining.id != approval.interrupt_id


async def test_room_approval_audit_records_the_outcome_without_exposing_the_private_run(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, _, _ = await _pause(db, monkeypatch)
    approval = rows.approval
    assert approval is not None
    await service.audit_requested(db, approval)
    await db.commit()
    reply = await client.post(
        f"/api/approvals/{approval.id}/decision", json={"decisions": [{"type": "reject"}]}
    )
    assert reply.status_code == 200, reply.text
    events = (
        await db.scalars(
            select(AuditEvent).where(
                AuditEvent.target_type == "approval_request",
                AuditEvent.target_id == str(approval.id),
            )
        )
    ).all()
    assert {event.action for event in events} == {"approval.requested", "approval.decided"}
    for event in events:
        assert event.run_id is None and event.target_name_snapshot is None
        assert set(event.event_metadata or {}) == {"source", "status", "channel", "decision_no"}

    query = {"scope": "mine", "target_type": "approval_request"}
    audit = await client.get("/api/audit-events", params=query)
    assert audit.status_code == 200, audit.text
    assert {item["id"] for item in audit.json()["items"]} == {str(event.id) for event in events}
    for private_value in (
        str(rows.conversation.id),
        str(rows.run.id),
        approval.interrupt_id,
        approval.args_digest,
        approval.actions[0]["name"],
    ):
        assert private_value not in audit.text
    filtered = await client.get("/api/audit-events", params={**query, "run_id": str(rows.run.id)})
    assert filtered.status_code == 200 and filtered.json()["items"] == []


async def test_ordinary_rollout_off_accepts_once_without_resuming(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows, _, _ = await _pause(db, monkeypatch)
    approval = rows.approval
    assert approval is not None
    tenant = await db.get(Tenant, rows.actor.tenant_id)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.commit()
    reply = await client.post(
        f"/api/approvals/{approval.id}/decision", json={"decisions": [{"type": "reject"}]}
    )
    assert reply.status_code == 200, reply.text
    await db.refresh(rows.assignment)
    await db.refresh(approval)
    assert (rows.assignment.status, rows.assignment.wait_reason, rows.assignment.hold_reason) == (
        "waiting",
        "held",
        "approval",
    )
    assert (
        approval.status == "rejected"
        and approval.room_resume_encrypted
        and approval.resumed_run_id is None
    )
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1


@pytest.mark.parametrize("case", ["allowed", "no_reject", "revoked"])
async def test_expiry_preserves_the_rejection_capability_and_current_requester(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    rows, _, _ = await _pause(db, monkeypatch)
    approval = rows.approval
    assert approval is not None
    approval.expires_at = service.now() - timedelta(seconds=2)
    if case == "no_reject":
        approval.actions = [{"name": "<redacted>", "allowed_decisions": ["approve"]}]
    if case == "revoked":
        rows.period.ended_at = service.now()
    await db.commit()
    await inbox._expire_room(db, approval, rows.actor)
    await db.refresh(approval)
    await db.refresh(rows.assignment)
    assert approval.resumed_run_id is None
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1
    if case == "allowed":
        assert (approval.status, rows.assignment.status, rows.assignment.queue_priority) == (
            "expired",
            "queued",
            1,
        )
        assert approval.room_resume_encrypted and approval.decisions == ["reject"]
    else:
        assert approval.status == ("canceled" if case == "revoked" else "expired")
        assert not approval.decisions and approval.room_resume_encrypted is None
        assert rows.assignment.status == "failed" and rows.assignment.force_new_conversation


async def test_ineligible_reminder_does_not_starve_the_next_page(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.approval_request import ApprovalRequest
    from app.models.notification import Notification

    rows, _, _ = await _pause(db, monkeypatch)
    approval = rows.approval
    assert approval is not None
    approval.expires_at = service.now() + timedelta(minutes=20)
    stale = ApprovalRequest(
        tenant_id=approval.tenant_id,
        org_id=approval.org_id,
        source="room",
        conversation_id=approval.conversation_id,
        room_assignment_id=approval.room_assignment_id,
        run_id=approval.run_id,
        agent_id=approval.agent_id,
        interrupt_id="obsolete-cell",
        subject_user_id=approval.subject_user_id,
        requester_user_id=approval.requester_user_id,
        decider_user_id=approval.decider_user_id,
        args_digest=approval.args_digest,
        actions=approval.actions,
        expires_at=approval.expires_at - timedelta(minutes=5),
    )
    db.add(stale)
    await db.commit()
    original = service.due_for_notice

    async def one_at_a_time(session: AsyncSession, **kw: Any) -> list[ApprovalRequest]:
        return await original(session, limit=1, **kw)

    monkeypatch.setattr(service, "due_for_notice", one_at_a_time)
    assert await inbox.notify_expiring() == 1
    assert await inbox.notify_expiring() == 0
    assert list(
        await db.scalars(
            select(Notification.target_id).where(Notification.kind == "approval.expiring")
        )
    ) == [approval.id]


async def test_expiry_retries_when_current_permission_cannot_be_confirmed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.exceptions import AppError

    rows, _, _ = await _pause(db, monkeypatch)
    approval = rows.approval
    assert approval is not None
    approval.expires_at = service.now() - timedelta(seconds=1)
    await db.commit()

    async def unavailable(*args: Any, **kwargs: Any) -> None:
        raise AppError("authz_unavailable", "authorization projection is pending", 503)

    with monkeypatch.context() as unavailable_graph:
        unavailable_graph.setattr(room_waits, "room_context_for_approval", unavailable)
        assert await inbox.expire_due() == 0
    await db.refresh(approval)
    assert approval.status == "pending" and approval.decision_no == 0
    assert await db.scalar(select(func.count()).select_from(ConversationRun)) == 1
    assert await inbox.expire_due() == 1
    await db.refresh(approval)
    assert approval.status == "expired" and approval.decision_no == 1
    assert approval.room_resume_encrypted is not None and approval.resumed_run_id is None
