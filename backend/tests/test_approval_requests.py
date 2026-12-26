"""Approval requests: recorded per approval interrupt, decided exactly once (plan 17.2)."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import recording, service
from app.authz.org_context import OrgContext
from app.dependencies import CurrentUser
from app.exceptions import ConflictError
from app.models.approval_request import ApprovalRequest
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.notification import Notification
from app.models.organization import OrganizationMember, TenantMember
from app.models.user import User
from app.services import ag_ui_deferred_delivery
from tests.authz.g03_support import (
    ag_ui_resume_input,
    approval_payload,
    resume_runs,
    seed_conversation,
    seed_interrupted,
    stub_pending_checkpoint,
)
from tests.authz.queue_resource_fixture import queue_resource_sql
from tests.authz.test_private_queue_worker_read_order import private_selects
from tests.authz.unit_scope_fixture import ensure_unit_scope
from tests.test_ag_ui_command_http import detached_reader as detached_reader

SECRET = "sk-live-approval-secret-123"
ASK = {
    "action_requests": [{"name": "ask_user", "args": {"question": "?"}}],
    "review_configs": [{"action_name": "ask_user", "allowed_decisions": ["respond"]}],
}


def _payload(**args: Any) -> dict[str, Any]:
    payload = approval_payload()
    payload["action_requests"][1]["args"] = {"to": "a@example.com", **args}
    return payload


async def _interrupted_run(db: AsyncSession, conversation: Conversation) -> ConversationRun:
    await ensure_unit_scope(
        db, CurrentUser(id=conversation.user_id, email="owner@example.test", name="Owner")
    )
    run_id = await seed_interrupted(db, conversation, approval_payload())
    run = await db.get(ConversationRun, run_id)
    assert run is not None
    run.tenant_id, run.org_id = conversation.tenant_id, conversation.org_id
    run.run_source = "TRIGGER"
    await db.commit()
    return run


async def _record(
    db: AsyncSession, run: ConversationRun, *interrupts: service.PendingInterrupt
) -> list[ApprovalRequest]:
    rows = await service.record_pending(
        db, run, interrupts, origin=service.RunOrigin("Mail agent"), secret_values=[SECRET]
    )
    await db.commit()
    return rows


@pytest.mark.parametrize("source", ["CHAT", "API", "TRIGGER", "SUBAGENT", "WORKFLOW"])
async def test_approval_inherits_each_registered_execution_source(
    db: AsyncSession, source: str
) -> None:
    run = await _interrupted_run(db, await seed_conversation(db))
    run.run_source = source
    [row] = await _record(db, run, service.PendingInterrupt("intr-1", _payload()))
    assert row.source == source.lower()


@pytest.mark.parametrize("conversation_source", ["room", "future"])
async def test_chat_cannot_issue_a_personal_approval_for_an_unbound_conversation(
    db: AsyncSession, conversation_source: str
) -> None:
    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)
    run.run_source = "CHAT"
    conversation.source = conversation_source
    await db.flush()
    with pytest.raises(ConflictError, match="execution source"):
        await _record(db, run, service.PendingInterrupt("intr-1", _payload()))
    assert await db.scalar(select(ApprovalRequest.id)) is None


@pytest.mark.parametrize(
    ("source", "explicit"),
    [
        ("FUTURE", None),
        ("FUTURE", "chat"),
        ("", None),
        ("CHANNEL", None),
        ("CHAT", ""),
        ("CHAT", "registration"),
        *[
            (stored, claimed)
            for stored in ("CHAT", "TRIGGER", "API", "SUBAGENT", "WORKFLOW")
            for claimed in ("chat", "trigger", "api", "subagent", "workflow")
            if stored.lower() != claimed
        ],
    ],
)
async def test_unrecognized_or_mismatched_approval_source_creates_no_request(
    db: AsyncSession, source: str, explicit: str | None
) -> None:
    run = await _interrupted_run(db, await seed_conversation(db))
    run.run_source = source
    await db.flush()
    with pytest.raises(ConflictError, match="execution source"):
        await service.record_pending(
            db,
            run,
            [service.PendingInterrupt("intr-1", _payload())],
            origin=service.RunOrigin(source=explicit),
        )
    assert (
        await db.scalar(select(ApprovalRequest.id).where(ApprovalRequest.run_id == run.id)) is None
    )


@pytest.mark.asyncio
async def test_only_approval_interrupts_get_a_row_with_masked_arguments(db: AsyncSession) -> None:
    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)
    payload = _payload(token=SECRET)

    rows = await _record(
        db,
        run,
        service.PendingInterrupt("intr-1", payload),
        service.PendingInterrupt("ask-1", ASK),
    )

    [row] = rows
    assert (row.interrupt_id, row.status, row.source, row.attempt) == (
        "intr-1",
        "pending",
        "trigger",
        1,
    )
    assert (row.subject_user_id, row.decider_user_id) == (run.user_id, run.user_id)
    assert row.policy_version == run.runtime_policy_version and row.agent_name == "Mail agent"
    assert [a["name"] for a in row.actions] == ["execute_in_skill", "send_email"]
    assert row.actions[1]["allowed_decisions"] == ["approve", "edit", "reject"]
    assert SECRET not in str(row.actions)
    assert row.actions[1]["args"]["to"] == "a@example.com"
    assert row.args_digest == service.args_digest(payload)
    expires = service.aware(row.expires_at) - service.now()
    assert timedelta(hours=23) < expires <= timedelta(hours=24)
    assert await _record(db, run, service.PendingInterrupt("intr-1", payload)) == []


@pytest.mark.asyncio
async def test_the_same_call_asked_again_is_the_next_attempt(db: AsyncSession) -> None:
    conversation = await seed_conversation(db)
    first = await _interrupted_run(db, conversation)
    await _record(db, first, service.PendingInterrupt("intr-1", _payload()))
    second = await _interrupted_run(db, conversation)

    [again] = await _record(db, second, service.PendingInterrupt("intr-2", _payload()))

    assert again.attempt == 2


async def _pending(db: AsyncSession) -> tuple[ConversationRun, ApprovalRequest]:
    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)
    [row] = await _record(db, run, service.PendingInterrupt("intr-1", _payload()))
    return run, row


def _claim(run: ConversationRun, *decisions: str, channel: str = "inbox") -> service.Claim:
    return service.Claim(
        run_id=run.id,
        decisions={"intr-1": list(decisions)},
        channel=channel,
        actor_id=run.user_id,
        resumed_run_id=None,
    )


@pytest.mark.asyncio
async def test_a_request_is_decided_exactly_once(db: AsyncSession) -> None:
    run, row = await _pending(db)

    [decided] = await service.claim(db, _claim(run, "approve", "reject"))
    await db.commit()

    assert (decided.status, decided.channel, decided.decision_no) == ("approved", "inbox", 1)
    assert decided.decisions == ["approve", "reject"] and decided.decided_by == run.user_id
    with pytest.raises(service.ApprovalStale) as stale:
        await service.claim(db, _claim(run, "reject", "reject", channel="chat"))
    assert stale.value.status == "approved"
    await db.refresh(row)
    assert (row.status, row.decision_no) == ("approved", 1)


@pytest.mark.parametrize(
    ("decisions", "status"),
    [(("reject", "reject"), "rejected"), (("approve", "edit"), "edited")],
)
@pytest.mark.asyncio
async def test_the_decision_names_the_outcome(
    db: AsyncSession, decisions: tuple[str, ...], status: str
) -> None:
    run, _row = await _pending(db)
    [decided] = await service.claim(db, _claim(run, *decisions))
    assert decided.status == status


@pytest.mark.asyncio
async def test_an_expired_request_can_no_longer_be_approved(db: AsyncSession) -> None:
    run, row = await _pending(db)
    row.expires_at = service.now() - timedelta(seconds=1)
    await db.commit()

    with pytest.raises(service.ApprovalStale) as stale:
        await service.claim(db, _claim(run, "approve", "approve"))
    assert stale.value.status == "expired"
    assert [r.id for r in await service.due_for_expiry(db)] == [row.id]

    [expired] = await service.claim(db, _claim(run, "reject", "reject", channel="expiry"))
    assert (expired.status, expired.channel) == ("expired", "expiry")


def _record_dispatch(monkeypatch: pytest.MonkeyPatch) -> list[uuid.UUID]:
    started: list[uuid.UUID] = []

    async def dispatch(run_id: uuid.UUID) -> None:
        started.append(run_id)

    monkeypatch.setattr(ag_ui_deferred_delivery, "dispatch_ag_ui_run", dispatch)
    return started


_APPROVE = {"decisions": [{"type": "approve"}, {"type": "approve"}]}


@pytest.mark.asyncio
@pytest.mark.usefixtures("detached_reader")
async def test_the_chat_card_claims_the_request_it_answers(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, row = await _pending(db)
    started = _record_dispatch(monkeypatch)
    conversation = await db.get(Conversation, run.conversation_id)
    assert conversation is not None

    stub_pending_checkpoint(monkeypatch, "intr-1", _payload())
    result = await client.post(
        f"/api/conversations/{conversation.id}/ag-ui/runs",
        json=ag_ui_resume_input(conversation.id, _APPROVE),
    )

    assert result.status_code == 200, result.text
    [resumed] = await resume_runs(db, conversation)
    await db.refresh(row)
    assert (row.status, row.channel, row.resumed_run_id) == ("approved", "chat", resumed.id)
    assert started == [resumed.id]


@pytest.mark.asyncio
@pytest.mark.usefixtures("detached_reader")
async def test_late_worker_does_not_reopen_an_approval_after_the_chat_answer(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:

    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)
    context = OrgContext(
        user_id=run.user_id, org_id=conversation.org_id, tenant_id=conversation.tenant_id
    )
    _record_dispatch(monkeypatch)
    stub_pending_checkpoint(monkeypatch, "intr-1", _payload())
    result = await client.post(
        f"/api/conversations/{conversation.id}/ag-ui/runs",
        json=ag_ui_resume_input(conversation.id, {"decisions": [{"type": "reject"}] * 2}),
    )
    assert result.status_code == 200, result.text
    [resumed] = await resume_runs(db, conversation)
    assert resumed.parent_run_id == run.id

    async def checkpoint(_id: uuid.UUID) -> list[service.PendingInterrupt]:
        return [service.PendingInterrupt("intr-1", _payload())]

    monkeypatch.setattr(recording, "checkpoint_interrupts", checkpoint)
    assert await recording.record_interrupted_run(run.id, context) == []
    [reconstructed] = (await db.scalars(select(ApprovalRequest))).all()
    assert (reconstructed.status, reconstructed.resumed_run_id) == ("rejected", resumed.id)
    assert (
        await db.scalar(select(Notification.id).where(Notification.kind == "approval.requested"))
        is None
    )


@pytest.mark.asyncio
async def test_delayed_recorder_cannot_attribute_a_newer_checkpoint_to_an_older_run(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:

    conversation = await seed_conversation(db)
    earlier = await _interrupted_run(db, conversation)
    latest = await _interrupted_run(db, conversation)
    context = OrgContext(
        user_id=latest.user_id, org_id=conversation.org_id, tenant_id=conversation.tenant_id
    )
    current = _payload(to="b@example.com")

    async def checkpoint(_id: uuid.UUID) -> list[service.PendingInterrupt]:
        return [service.PendingInterrupt("intr-1", current)]

    monkeypatch.setattr(recording, "checkpoint_interrupts", checkpoint)
    assert await recording.record_interrupted_run(earlier.id, context) == []
    [row] = await recording.record_interrupted_run(latest.id, context)
    assert row.run_id == latest.id and row.args_digest == service.args_digest(current)
    assert list(await db.scalars(select(ApprovalRequest.id))) == [row.id]


@pytest.mark.asyncio
async def test_recorder_requires_its_checkpoint_and_keeps_parallel_approval_requests(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)
    context = OrgContext(
        user_id=run.user_id, org_id=conversation.org_id, tenant_id=conversation.tenant_id
    )
    pending = [service.PendingInterrupt("other", _payload(to="other@example.com"))]

    async def checkpoint(_id: uuid.UUID) -> list[service.PendingInterrupt]:
        return pending

    monkeypatch.setattr(recording, "checkpoint_interrupts", checkpoint)
    assert await recording.record_interrupted_run(run.id, context) == []
    pending.append(service.PendingInterrupt("intr-1", _payload()))
    rows = await recording.record_interrupted_run(run.id, context)
    assert {(row.run_id, row.interrupt_id) for row in rows} == {
        (run.id, "intr-1"),
        (run.id, "other"),
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("revocation", ["organization", "company", "account"])
async def test_recorder_skips_an_owner_who_lost_membership_before_the_hook(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, revocation: str
) -> None:
    from unittest.mock import AsyncMock

    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)
    context = OrgContext(
        user_id=run.user_id, org_id=conversation.org_id, tenant_id=conversation.tenant_id
    )
    if revocation == "account":
        owner = await db.get(User, context.user_id)
        assert owner is not None
        owner.is_active = False
    elif revocation == "company":
        company_member = await db.get(TenantMember, (context.tenant_id, context.user_id))
        assert company_member is not None
        await db.delete(company_member)
    else:
        org_member = await db.get(OrganizationMember, (context.org_id, context.user_id))
        assert org_member is not None
        await db.delete(org_member)
    await db.commit()
    checkpoint = AsyncMock(return_value=[service.PendingInterrupt("intr-1", _payload())])
    monkeypatch.setattr(recording, "checkpoint_interrupts", checkpoint)
    with queue_resource_sql(db) as statements:
        assert await recording.record_interrupted_run(run.id, context) == []
    assert private_selects(statements) == []
    checkpoint.assert_not_awaited()
    assert await db.scalar(select(ApprovalRequest.id)) is None
    assert (
        await db.scalar(select(Notification.id).where(Notification.kind == "approval.requested"))
        is None
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("detached_reader")
async def test_a_card_answer_after_the_inbox_decided_is_stale_and_starts_nothing(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _row = await _pending(db)
    await service.claim(db, _claim(run, "reject", "reject"))
    await db.commit()
    started = _record_dispatch(monkeypatch)
    conversation = await db.get(Conversation, run.conversation_id)
    assert conversation is not None

    stub_pending_checkpoint(monkeypatch, "intr-1", _payload())
    result = await client.post(
        f"/api/conversations/{conversation.id}/ag-ui/runs",
        json=ag_ui_resume_input(conversation.id, _APPROVE),
    )

    assert result.status_code == 409
    assert result.json()["error"]["code"] == "STALE_INTERRUPT"
    assert await resume_runs(db, conversation) == [] and started == []


@pytest.mark.asyncio
@pytest.mark.usefixtures("detached_reader")
async def test_an_ag_ui_approval_after_expiry_is_refused(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, row = await _pending(db)
    row.expires_at = service.now() - timedelta(minutes=1)
    await db.commit()
    started = _record_dispatch(monkeypatch)
    conversation = await db.get(Conversation, run.conversation_id)
    assert conversation is not None

    stub_pending_checkpoint(monkeypatch, "intr-1", _payload())
    result = await client.post(
        f"/api/conversations/{run.conversation_id}/ag-ui/runs",
        json=ag_ui_resume_input(conversation.id, _APPROVE),
    )

    assert result.status_code == 409
    assert await resume_runs(db, conversation) == [] and started == []


@pytest.mark.asyncio
async def test_the_worker_hook_records_from_the_checkpoint_and_notifies_unattended(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.conftest import TEST_USER_ID

    conversation = await seed_conversation(db)
    run = await _interrupted_run(db, conversation)

    async def checkpoint(_id: uuid.UUID) -> list[service.PendingInterrupt]:
        return [service.PendingInterrupt("intr-1", _payload())]

    monkeypatch.setattr(recording, "checkpoint_interrupts", checkpoint)
    context = OrgContext(
        tenant_id=conversation.tenant_id, org_id=conversation.org_id, user_id=TEST_USER_ID
    )

    [row] = await recording.record_interrupted_run(run.id, context)

    notes = list(
        await db.scalars(select(Notification).where(Notification.kind == "approval.requested"))
    )
    assert [n.target_id for n in notes] == [row.id]
    assert notes[0].user_id == row.decider_user_id and notes[0].link == "/approvals"


async def test_only_matching_parent_requests_follow_a_resume(db: AsyncSession) -> None:
    parent = await _interrupted_run(db, await seed_conversation(db))
    slots = {
        name: service.PendingInterrupt(name, _payload(), ("original",))
        for name in ("kept", "legacy", "namespace", "args", "source", "decider", "done")
    }
    original = {row.interrupt_id: row for row in await _record(db, parent, *slots.values())}
    other = User(email="other-approver@example.test", name="Other")
    db.add(other)
    await db.flush()
    original["source"].source = "chat"
    original["decider"].decider_user_id = other.id
    original["done"].status = "canceled"
    stamp = service.now()
    original["kept"].expiring_notified_at = stamp
    child = ConversationRun(
        user_id=parent.user_id,
        tenant_id=parent.tenant_id,
        org_id=parent.org_id,
        conversation_id=parent.conversation_id,
        agent_id=parent.agent_id,
        source="resume",
        parent_run_id=parent.id,
        run_source=parent.run_source,
        status="interrupted",
        interrupt_id="kept",
    )
    db.add(child)
    await db.flush()
    slots.update(
        namespace=service.PendingInterrupt("namespace", _payload(), ("different",)),
        args=service.PendingInterrupt("args", _payload(body="updated"), ("original",)),
        legacy=service.PendingInterrupt("legacy", _payload()),
        missing=service.PendingInterrupt("missing", _payload()),
    )
    created = await service.record_pending(
        db,
        child,
        [slots.pop("kept")],
        origin=service.RunOrigin("Mail agent"),
        carry=True,
        siblings=slots.values(),
    )
    await db.commit()
    assert not created
    rows = list(await db.scalars(select(ApprovalRequest).execution_options(populate_existing=True)))
    assert {r.id: r.run_id for r in rows} == {
        row.id: child.id if name in {"kept", "legacy"} else parent.id
        for name, row in original.items()
    }
    notice = original["kept"].expiring_notified_at
    assert notice is not None and service.aware(notice) == stamp
