"""The conversation that asked for the work shows what its tasks wait to be allowed.

The request is the task's own approval request: the parent conversation only lists it,
and the user's answer goes through the inbox decision, once, for that task alone.
"""

from __future__ import annotations

import uuid
from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import inbox, recording, service
from app.async_tasks import results, slots
from app.async_tasks import service as tasks
from app.conversation_runs.jobs import enqueue_run
from app.dependencies import CurrentUser
from app.models.approval_request import ApprovalRequest
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.services.agent_execution_acceptance import (
    OwnedExecutionRequest,
    accept_owned_execution,
)
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.test_async_task_turns import _finish, _jobs, _many, _working
from tests.test_async_tasks import OWNER, Parent, _inbox, _run
from tests.test_async_tasks import background_work_on as background_work_on
from tests.test_async_tasks import parent as parent

USER = CurrentUser(id=TEST_USER_ID, email="owner@example.com", name="Owner")
MAIL = {"to": "partner@example.com", "subject": "견적 요청", "body": "견적을 보내 주세요."}


def _mail(interrupt_id: str) -> service.PendingInterrupt:
    return service.PendingInterrupt(
        interrupt_id,
        {
            "action_requests": [
                {"name": "send_mail", "args": MAIL, "description": "메일을 보냅니다."}
            ],
            "review_configs": [
                {"action_name": "send_mail", "allowed_decisions": ["approve", "reject"]}
            ],
        },
    )


async def _ask(
    db: AsyncSession, job: IndependentChatJob, monkeypatch: pytest.MonkeyPatch
) -> ApprovalRequest:
    """The task's run stops for the user's approval of a mail it wants to send."""
    await _finish(db, job.child_run_id, "interrupted", interrupt_id="send-mail")
    job.pending_approval_run_id = job.child_run_id
    await db.commit()
    monkeypatch.setattr(
        recording, "checkpoint_interrupts", AsyncMock(return_value=[_mail("send-mail")])
    )
    [row] = await recording.record_interrupted_run(job.child_run_id, OWNER, secret_values=[])
    return row


@pytest.fixture
def resumes(monkeypatch: pytest.MonkeyPatch) -> list[tuple[uuid.UUID, list[str]]]:
    """Stand in for the checkpoint-backed resume: the same claim, run and worker handoff."""
    started: list[tuple[uuid.UUID, list[str]]] = []

    async def respond(db: AsyncSession, *, row: ApprovalRequest, decisions: Any, **_: Any) -> None:
        assert row.conversation_id is not None and row.agent_id is not None
        assert row.run_id is not None and row.interrupt_id is not None
        accepted = await accept_owned_execution(
            db,
            OwnedExecutionRequest(
                conversation_id=row.conversation_id,
                root_agent_id=row.agent_id,
                context=OWNER,
                source="chat",
                run_source="resume",
                parent_run_id=row.run_id,
                interrupt_id=row.interrupt_id,
                input_preview=None,
            ),
        )
        kinds = [str(decision["type"]) for decision in decisions]
        await service.claim(
            db,
            service.Claim(
                run_id=row.run_id,
                decisions={row.interrupt_id: kinds},
                channel="inbox",
                actor_id=TEST_USER_ID,
                resumed_run_id=accepted.run_id,
            ),
        )
        await enqueue_run(db, OWNER, run_id=accepted.run_id)
        await db.commit()
        started.append((accepted.run_id, kinds))

    monkeypatch.setattr(inbox, "_respond", respond)
    return started


async def _decide(db: AsyncSession, row: ApprovalRequest, kind: str) -> ApprovalRequest:
    return await inbox.decide(
        db,
        approval_id=row.id,
        decisions=[{"type": kind}],
        user=USER,
        context=OWNER,
        request=None,
    )


async def test_the_parent_conversation_lists_only_its_own_tasks_requests(
    db: AsyncSession, client: AsyncClient, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = await _many(db, parent, 3)
    row = await _ask(db, jobs[0], monkeypatch)

    mine = await service.list_for_decider(
        db, OWNER, pending=True, limit=10, parent_conversation_id=parent.scope.conversation_id
    )
    assert [item.id for item in mine] == [row.id]
    # What the user is asked is the task's own request, shown as the inbox shows it.
    assert (mine[0].conversation_id, mine[0].run_id) == (
        jobs[0].child_conversation_id,
        jobs[0].child_run_id,
    )
    assert mine[0].actions[0]["name"] == "send_mail" and mine[0].actions[0]["args"] == MAIL
    for other in (jobs[0].child_conversation_id, uuid.uuid4()):
        assert (
            await service.list_for_decider(
                db, OWNER, pending=True, limit=10, parent_conversation_id=other
            )
            == []
        )
    # Naming someone else's conversation shows another member nothing.
    stranger = unit_context(uuid.uuid4())
    assert (
        await service.list_for_decider(
            db,
            stranger,
            pending=True,
            limit=10,
            parent_conversation_id=parent.scope.conversation_id,
        )
        == []
    )

    response = await client.get(
        "/api/approvals", params={"parent_conversation_id": str(parent.scope.conversation_id)}
    )
    assert response.status_code == 200
    [shown] = response.json()["items"]
    assert shown["id"] == str(row.id) and shown["conversation_id"] == str(
        jobs[0].child_conversation_id
    )
    assert shown["actions"][0]["args"] == MAIL
    assert shown["actions"][0]["allowed_decisions"] == ["approve", "reject"]


async def test_a_decision_in_the_parent_conversation_resumes_that_task_once(
    db: AsyncSession,
    parent: Parent,
    monkeypatch: pytest.MonkeyPatch,
    resumes: list[tuple[uuid.UUID, list[str]]],
) -> None:
    jobs = await _many(db, parent, 10)
    mail, *others = jobs
    row = await _ask(db, mail, monkeypatch)
    for job in others:
        await _finish(db, job.child_run_id)
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) + len(steers) == 9

    decided = await _decide(db, row, "approve")

    assert (decided.status, decided.channel, decided.decided_by) == (
        "approved",
        "inbox",
        TEST_USER_ID,
    )
    [(resumed, kinds)] = resumes
    assert kinds == ["approve"] and decided.resumed_run_id == resumed
    assert await _working(db, parent) == {resumed}
    # A second click, another tab or the inbox: the request was decided once.
    for _ in range(2):
        with pytest.raises(inbox.InboxError) as stale:
            await _decide(db, row, "reject")
        assert stale.value.code == "approval_stale"
    assert len(resumes) == 1
    assert (
        await service.list_for_decider(
            db, OWNER, pending=True, limit=10, parent_conversation_id=parent.scope.conversation_id
        )
        == []
    )

    await _finish(db, resumed)
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    given = [entry.sender_task_id for entry in [*inputs, *steers]]
    assert len(given) == 10 and given.count(mail.id) == 1


async def test_a_rejection_reaches_only_the_task_that_asked(
    db: AsyncSession,
    parent: Parent,
    monkeypatch: pytest.MonkeyPatch,
    resumes: list[tuple[uuid.UUID, list[str]]],
) -> None:
    jobs = await _many(db, parent, 3)
    row = await _ask(db, jobs[0], monkeypatch)
    siblings = {job.child_run_id for job in jobs[1:]}

    decided = await _decide(db, row, "reject")

    # The tool's own rejection path: the run resumes with the refusal and never sends.
    assert (decided.status, list(decided.decisions or [])) == ("rejected", ["reject"])
    [(resumed, kinds)] = resumes
    assert kinds == ["reject"]
    assert await _working(db, parent) == {resumed, *siblings}
    for run_id in siblings:
        run = await _run(db, run_id)
        assert run.status == "queued" and run.cancel_requested_at is None


async def test_an_approval_given_while_three_tasks_work_is_kept_until_a_turn_is_free(
    db: AsyncSession,
    parent: Parent,
    monkeypatch: pytest.MonkeyPatch,
    resumes: list[tuple[uuid.UUID, list[str]]],
) -> None:
    jobs = await _many(db, parent, 5)
    row = await _ask(db, jobs[0], monkeypatch)
    busy = {job.child_run_id for job in jobs[1:4]}
    assert await _working(db, parent) == busy

    decided = await _decide(db, row, "approve")

    [(resumed, _kinds)] = resumes
    assert decided.status == "approved" and decided.resumed_run_id == resumed
    assert await _working(db, parent) == busy
    assert slots.is_parked((await _jobs(db))[resumed])
    [view] = [v for v in await tasks.list_tasks(db, parent.scope) if v.job.id == jobs[0].id]
    assert view.status == "pending" and await tasks.waits_for_turn(db, parent.scope, view)

    await _finish(db, jobs[1].child_run_id)
    assert resumed in await _working(db, parent)
    assert len(await _working(db, parent)) == 3
    # Nothing starts it a second time.
    await slots.recover_waiting()
    runs = await db.scalars(
        select(ConversationRun.id).where(
            ConversationRun.conversation_id == jobs[0].child_conversation_id,
            ConversationRun.source == "resume",
        )
    )
    assert list(runs) == [resumed]


async def test_a_follow_up_sent_while_the_task_waits_keeps_its_request(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    jobs = await _many(db, parent, 2)
    row = await _ask(db, jobs[0], monkeypatch)

    _view, receipt, stopped = await tasks.update_task(
        db, parent.scope, jobs[0].id, "참조에 팀장도 넣어 줘", "follow-up"
    )
    await db.commit()

    assert (receipt.placement, stopped) == ("held", None)
    current = await db.get(ApprovalRequest, row.id, populate_existing=True)
    assert current is not None and current.status == "pending"
    listed = await service.list_for_decider(
        db, OWNER, pending=True, limit=10, parent_conversation_id=parent.scope.conversation_id
    )
    assert [item.id for item in listed] == [row.id]


async def test_cancelling_the_waiting_task_withdraws_its_request(
    db: AsyncSession,
    parent: Parent,
    monkeypatch: pytest.MonkeyPatch,
    resumes: list[tuple[uuid.UUID, list[str]]],
) -> None:
    jobs = await _many(db, parent, 2)
    row = await _ask(db, jobs[0], monkeypatch)

    await tasks.cancel_task(db, parent.scope, jobs[0].id)
    await db.commit()

    assert (
        await service.list_for_decider(
            db, OWNER, pending=True, limit=10, parent_conversation_id=parent.scope.conversation_id
        )
        == []
    )
    with pytest.raises(inbox.InboxError):
        await _decide(db, row, "approve")
    assert resumes == []
    await results.deliver_job_result(jobs[0].id, OWNER)
    assert await _working(db, parent) == {jobs[1].child_run_id}


async def test_work_notices_switched_off_stop_the_notices_and_nothing_else(
    db: AsyncSession,
    client: AsyncClient,
    parent: Parent,
    monkeypatch: pytest.MonkeyPatch,
    resumes: list[tuple[uuid.UUID, list[str]]],
) -> None:
    from dataclasses import replace
    from typing import cast

    from app.async_tasks.service import TaskRefused
    from app.feature_settings import CHAT_WORK_NOTIFICATIONS, REGISTRY, Setting
    from app.models.chat_notification_outbox import ChatNotificationOutbox
    from app.services.independent_job_notifications import project_job_terminal
    from tests.test_async_tasks import _start

    async def end_as_worker(job: IndependentChatJob, run_id: uuid.UUID) -> None:
        await _finish(db, run_id)
        # The worker's terminal transition also leaves the user's notice of finished work.
        await project_job_terminal(db, await _run(db, run_id))
        await db.commit()

    async def notices() -> list[uuid.UUID]:
        return list(await db.scalars(select(ChatNotificationOutbox.source_id)))

    jobs = await _many(db, parent, 5)
    await end_as_worker(jobs[1], jobs[1].child_run_id)
    assert await notices() == [jobs[1].id]

    # The company's administrator turns the notices off while four tasks are unfinished.
    setting = REGISTRY[CHAT_WORK_NOTIFICATIONS]
    monkeypatch.setitem(
        cast("dict[str, Setting]", REGISTRY),
        CHAT_WORK_NOTIFICATIONS,
        replace(setting, defaults={"personal": True, "company": False}),
    )
    with pytest.raises(TaskRefused):
        async with db.begin_nested():
            await _start(db, parent, call="after-switch-off")

    row = await _ask(db, jobs[0], monkeypatch)
    for job in jobs[2:]:
        await end_as_worker(job, job.child_run_id)
    listing = await client.get(
        f"/api/conversations/{parent.scope.conversation_id}/independent-jobs"
    )
    shown = {item["id"]: item["status"] for item in listing.json()["jobs"]}
    assert listing.json()["enabled"] is False
    assert shown == {
        str(jobs[0].id): "waiting_for_approval",
        **{str(job.id): "completed" for job in jobs[1:]},
    }
    pending = await client.get(
        "/api/approvals", params={"parent_conversation_id": str(parent.scope.conversation_id)}
    )
    assert [item["id"] for item in pending.json()["items"]] == [str(row.id)]

    await _decide(db, row, "approve")
    [(resumed, _kinds)] = resumes
    assert await _working(db, parent) == {resumed}
    await end_as_worker(jobs[0], resumed)

    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    given = [entry.sender_task_id for entry in [*inputs, *steers]]
    assert sorted(given, key=str) == sorted((job.id for job in jobs), key=str)
    # Only the notice from before the switch exists; none was added for the four after.
    assert await notices() == [jobs[1].id]
