"""Every task is accepted at once; only some of a conversation's tasks work at a time.

The others wait their turn in the order they were accepted. A turn is given up when the
task's run ends, also when it stops for the user's approval, and the run the user's
decision starts waits like any other, ahead of work that has not begun.
"""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.async_tasks import results, service, slots
from app.async_tasks.service import TaskRefused
from app.async_tasks.tools import build_async_task_tools
from app.conversation_runs import site
from app.conversation_runs.jobs import enqueue_run
from app.feature_settings import (
    ASYNC_MAX_CONCURRENT,
    ASYNC_MAX_MINUTES,
    ASYNC_MAX_OPEN,
    REGISTRY,
    Setting,
    Stored,
    numeric_limit,
)
from app.models.conversation_run import ConversationRun
from app.models.independent_chat_job import IndependentChatJob
from app.models.job import Job
from app.services import conversation_run_queue_service
from app.services.agent_execution_acceptance import (
    OwnedExecutionRequest,
    accept_owned_execution,
)
from app.services.conversation_run_state import transition_run
from tests.test_async_tasks import OWNER, Parent, _end, _inbox, _run, _start
from tests.test_async_tasks import background_work_on as background_work_on
from tests.test_async_tasks import parent as parent


def _limit(monkeypatch: pytest.MonkeyPatch, key: str, value: int) -> None:
    setting = REGISTRY[key]
    monkeypatch.setitem(
        cast("dict[str, Setting]", REGISTRY),
        key,
        replace(setting, defaults={"personal": str(value), "company": str(value)}),
    )


async def _many(db: AsyncSession, parent: Parent, count: int) -> list[IndependentChatJob]:
    return [await _start(db, parent, call=f"research-{index}") for index in range(count)]


async def _jobs(db: AsyncSession) -> dict[uuid.UUID, Job]:
    rows = await db.scalars(
        select(Job).where(Job.type == site.RUN_JOB).execution_options(populate_existing=True)
    )
    return {uuid.UUID(str(job.idempotency_key)): job for job in rows}


async def _claimable(db: AsyncSession) -> set[uuid.UUID]:
    """The runs a worker may take now, or holds."""
    return {
        run_id
        for run_id, job in (await _jobs(db)).items()
        if job.state in ("queued", "running") and not slots.is_parked(job)
    }


async def _working(db: AsyncSession, parent: Parent) -> set[uuid.UUID]:
    """Tasks that hold a turn: an active run a worker may take or has taken."""
    claimable = await _claimable(db)
    active = await db.scalars(
        select(ConversationRun.id).where(
            ConversationRun.id.in_(claimable),
            ConversationRun.is_active,
            ConversationRun.status.in_(("queued", "running", "canceling")),
        )
    )
    return set(active)


async def _finish(db: AsyncSession, run_id: uuid.UUID, status: str = "completed", **more) -> None:
    """End the run as its worker does: terminal commit, then the turn, then the result."""
    await _end(db, run_id, status, **more)
    await slots.release_after_run(run_id, OWNER)
    await results.deliver_after_run(run_id, OWNER)


async def _resume(db: AsyncSession, job: IndependentChatJob, interrupted: uuid.UUID) -> uuid.UUID:
    """The run the user's approval starts, handed to the workers with its decision."""
    accepted = await accept_owned_execution(
        db,
        OwnedExecutionRequest(
            conversation_id=job.child_conversation_id,
            root_agent_id=job.child_agent_id,
            context=OWNER,
            source="chat",
            run_source="resume",
            parent_run_id=interrupted,
            interrupt_id="send-mail",
            input_preview=None,
        ),
    )
    await enqueue_run(db, OWNER, run_id=accepted.run_id)
    await db.commit()
    return accepted.run_id


async def test_ten_tasks_are_accepted_and_three_work_at_a_time(
    db: AsyncSession, parent: Parent
) -> None:
    jobs = await _many(db, parent, 10)

    assert len({job.id for job in jobs}) == 10
    # The same tool call again is the task it already started, not an eleventh one.
    assert (await _start(db, parent, call="research-7")).id == jobs[7].id
    assert await _working(db, parent) == {job.child_run_id for job in jobs[:3]}
    views = {view.job.id: view for view in await service.list_tasks(db, parent.scope)}
    assert [views[job.id].status for job in jobs] == ["pending"] * 10
    assert [await service.waits_for_turn(db, parent.scope, views[job.id]) for job in jobs] == [
        *[False] * 3,
        *[True] * 7,
    ]

    seen = 3
    for index, job in enumerate(jobs):
        await _finish(db, job.child_run_id)
        working = await _working(db, parent)
        seen = max(seen, len(working))
        # Turns are handed out in the order the tasks were accepted.
        assert working == {later.child_run_id for later in jobs[index + 1 : index + 4]}
    assert seen == 3
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert len(inputs) + len(steers) == 10
    assert {row.sender_task_id for row in [*inputs, *steers]} == {job.id for job in jobs}


async def test_the_model_is_told_an_accepted_task_waits_instead_of_being_refused(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limit(monkeypatch, ASYNC_MAX_CONCURRENT, 1)
    tools = {tool.name: tool for tool in build_async_task_tools(parent.scope, (parent.target,))}
    start = tools["start_async_task"]
    ask = {"description": "업체를 조사해 줘", "subagent_type": "child"}

    first = await start.ainvoke({"type": "tool_call", "id": "a", "name": start.name, "args": ask})
    second = await start.ainvoke({"type": "tool_call", "id": "b", "name": start.name, "args": ask})
    again = await start.ainvoke({"type": "tool_call", "id": "b", "name": start.name, "args": ask})

    assert first.content.startswith("Launched async subagent. task_id: ")
    assert second.content.startswith("Accepted async subagent.")
    assert "task_id: " in second.content and second.content == again.content
    assert "pending" in start.description and "Do NOT start a pending task again" in (
        start.description
    )
    assert len(await service.list_tasks(db, parent.scope)) == 2


async def test_a_task_waiting_for_approval_gives_its_turn_to_the_next_one(
    db: AsyncSession, parent: Parent
) -> None:
    jobs = await _many(db, parent, 10)
    mail, *others = jobs

    await _finish(db, mail.child_run_id, "interrupted", interrupt_id="send-mail")

    assert await _working(db, parent) == {job.child_run_id for job in jobs[1:4]}
    # Nobody decides: the other nine still finish, three at a time.
    for job in others:
        await _finish(db, job.child_run_id)
        assert len(await _working(db, parent)) <= 3
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert {row.sender_task_id for row in [*inputs, *steers]} == {job.id for job in others}
    assert len(inputs) + len(steers) == 9
    assert (await _run(db, mail.child_run_id)).status == "interrupted"
    assert await _working(db, parent) == set()
    (waiting,) = [v for v in await service.list_tasks(db, parent.scope) if v.status == "waiting"]
    assert waiting.job.id == mail.id


async def test_an_approved_task_waits_for_a_turn_and_resumes_once_ahead_of_new_work(
    db: AsyncSession, parent: Parent
) -> None:
    jobs = await _many(db, parent, 6)
    mail = jobs[0]
    await _finish(db, mail.child_run_id, "interrupted", interrupt_id="send-mail")
    assert await _working(db, parent) == {job.child_run_id for job in jobs[1:4]}

    resumed = await _resume(db, mail, mail.child_run_id)

    # The decision is kept with the accepted run; it does not push a working task out.
    assert (await _run(db, resumed)).status == "queued"
    assert await _working(db, parent) == {job.child_run_id for job in jobs[1:4]}
    assert slots.is_parked((await _jobs(db))[resumed])
    await _finish(db, jobs[1].child_run_id)
    # The freed turn goes to the approved task, before tasks that never started.
    assert await _working(db, parent) == {resumed, jobs[2].child_run_id, jobs[3].child_run_id}
    # Handing the same run over again changes nothing.
    await enqueue_run(db, OWNER, run_id=resumed)
    await db.commit()
    assert len([run for run in await _jobs(db) if run == resumed]) == 1

    await _finish(db, resumed)
    await db.refresh(mail)
    assert mail.result_delivered_run_id == resumed
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert [row.sender_task_id for row in [*inputs, *steers]].count(mail.id) == 1


async def test_looking_for_free_turns_again_starts_nothing_more(
    db: AsyncSession, parent: Parent
) -> None:
    jobs = await _many(db, parent, 8)
    for job in jobs[:2]:
        await _end(db, job.child_run_id)

    # Two workers end two runs and each looks for free turns, one after the other here;
    # the PostgreSQL suite runs them at once (tests/integration/test_async_task_concurrency).
    first = await slots.release_parent(parent.scope.conversation_id, OWNER)
    second = await slots.release_parent(parent.scope.conversation_id, OWNER)

    assert first == [jobs[3].child_run_id, jobs[4].child_run_id] and second == []
    assert await _working(db, parent) == {job.child_run_id for job in jobs[2:5]}


async def test_a_task_cancelled_while_it_waits_never_starts(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.services.conversation_run_cancellation_recovery import (
        finalize_workerless_cancel_before_start,
    )
    from app.services.conversation_run_queue_worker import _session_factory

    jobs = await _many(db, parent, 5)
    waiting = jobs[3]

    _view, stopped = await service.cancel_task(db, parent.scope, waiting.id)
    await db.commit()
    assert stopped == waiting.child_run_id
    # A turn that comes free while the stop is being settled is not given to it.
    await _finish(db, jobs[0].child_run_id)
    assert await _working(db, parent) == {
        jobs[1].child_run_id,
        jobs[2].child_run_id,
        jobs[4].child_run_id,
    }

    await finalize_workerless_cancel_before_start(
        session_factory=_session_factory(), protected_run_ids=()
    )
    await slots.recover_waiting()
    assert (await _run(db, waiting.child_run_id)).status == "canceled"
    # No worker would ever claim the job of a run that ended while it waited.
    assert (await _jobs(db))[waiting.child_run_id].state == "canceled"
    for job in (jobs[1], jobs[2], jobs[4]):
        await _finish(db, job.child_run_id)
    assert await _working(db, parent) == set()
    assert waiting.child_run_id not in await _claimable(db)
    inputs, steers = await _inbox(db, parent.scope.conversation_id)
    assert waiting.id not in {row.sender_task_id for row in [*inputs, *steers]}


async def test_waiting_for_a_turn_uses_none_of_the_tasks_time(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limit(monkeypatch, ASYNC_MAX_MINUTES, 10)
    jobs = await _many(db, parent, 4)
    last = jobs[3]
    long_ago = datetime.now(UTC) - timedelta(minutes=45)
    for job in jobs:
        run = await _run(db, job.child_run_id)
        run.created_at = long_ago.replace(tzinfo=None)
        job.created_at = long_ago
    await db.commit()

    await results._stop_overdue(db, last, OWNER)
    await db.commit()
    assert last.timed_out_at is None

    # Its time starts with its turn, not with the request.
    await _finish(db, jobs[0].child_run_id)
    assert last.child_run_id in await _working(db, parent)
    await results._stop_overdue(db, last, OWNER)
    await db.commit()
    assert last.timed_out_at is None

    child = await _run(db, last.child_run_id)
    await transition_run(db, child, "running", worker_instance_id="child")
    child.started_at = datetime.now(UTC).replace(tzinfo=None) - timedelta(minutes=11)
    await db.commit()
    await results._stop_overdue(db, last, OWNER)
    await db.commit()
    assert last.timed_out_at is not None


async def test_a_run_left_waiting_by_a_stopped_task_is_cancelled_instead_of_started(
    db: AsyncSession, parent: Parent
) -> None:
    from app.services.conversation_run_cancellation_recovery import (
        finalize_workerless_cancel_before_start,
    )
    from app.services.conversation_run_queue_worker import _session_factory

    jobs = await _many(db, parent, 4)
    stopped = jobs[3]
    # The stop was recorded without seeing this run (an approval decided as the task
    # was being cancelled accepts its run just after): nothing asked the run to stop.
    stopped.cancel_requested_at = datetime.now(UTC)
    await db.commit()

    await _finish(db, jobs[0].child_run_id)
    assert stopped.child_run_id not in await _working(db, parent)
    assert len(await _working(db, parent)) == 2
    assert (await _run(db, stopped.child_run_id)).status == "queued"

    await slots.recover_waiting()
    assert (await _run(db, stopped.child_run_id)).status == "canceling"
    await finalize_workerless_cancel_before_start(
        session_factory=_session_factory(), protected_run_ids=()
    )
    await slots.recover_waiting()
    assert (await _run(db, stopped.child_run_id)).status == "canceled"
    assert (await _jobs(db))[stopped.child_run_id].state == "canceled"


async def test_a_follow_up_to_a_finished_task_waits_its_turn_too(
    db: AsyncSession, parent: Parent
) -> None:
    jobs = await _many(db, parent, 4)
    done = jobs[0]
    await _finish(db, done.child_run_id)
    assert await _working(db, parent) == {job.child_run_id for job in jobs[1:4]}

    _view, receipt, _stopped = await service.update_task(
        db, parent.scope, done.id, "가격도 비교해", "follow-up"
    )
    await db.commit()
    claimed = await conversation_run_queue_service.claim_next_input(
        db, conversation_id=done.child_conversation_id, context=OWNER
    )
    assert claimed is not None and claimed.input.id == receipt.queued.id
    await enqueue_run(db, OWNER, run_id=claimed.run.id, input_id=claimed.input.id)
    await db.commit()

    assert await _working(db, parent) == {job.child_run_id for job in jobs[1:4]}
    await _finish(db, jobs[1].child_run_id)
    assert claimed.run.id in await _working(db, parent)


async def test_unfinished_tasks_are_capped_apart_from_the_tasks_that_work(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limit(monkeypatch, ASYNC_MAX_OPEN, 5)
    jobs = await _many(db, parent, 5)
    # A task waiting for the user's approval is unfinished, though it holds no turn.
    await _finish(db, jobs[0].child_run_id, "interrupted", interrupt_id="send-mail")

    with pytest.raises(TaskRefused, match="5 tasks are unfinished") as refused:
        await _start(db, parent, call="one-too-many")
    assert "was not accepted" in str(refused.value)
    await db.rollback()
    assert len(await service.list_tasks(db, parent.scope)) == 5

    await _finish(db, jobs[1].child_run_id)
    assert (await _start(db, parent, call="one-too-many")).id not in {job.id for job in jobs}
    # A follow-up that would open a finished task again counts like a new one.
    with pytest.raises(TaskRefused, match="unfinished"):
        await service.update_task(db, parent.scope, jobs[1].id, "더 찾아봐", "reopen")


def test_a_stored_limit_of_working_tasks_keeps_its_meaning() -> None:
    stored = Stored(kind="company", company={ASYNC_MAX_CONCURRENT: "3"})

    assert numeric_limit(ASYNC_MAX_CONCURRENT, stored) == 3
    # The new cap has its own key and default; nothing stored before reads as it.
    assert numeric_limit(ASYNC_MAX_OPEN, stored) == 20
    narrowed = Stored(
        kind="company",
        company={ASYNC_MAX_CONCURRENT: "3", ASYNC_MAX_OPEN: "10"},
        organization={ASYNC_MAX_OPEN: "50"},
    )
    assert numeric_limit(ASYNC_MAX_OPEN, narrowed) == 10


async def test_the_queue_recovery_leaves_waiting_runs_to_their_turn(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    from unittest.mock import AsyncMock

    from app.models.conversation_run_input import ConversationRunInput
    from app.services import conversation_run_queue_worker
    from app.services.conversation_run_queue_recovery import recover_conversation_queue

    jobs = await _many(db, parent, 5)
    launch = AsyncMock(return_value=None)
    monkeypatch.setattr(conversation_run_queue_worker, "launch_claimed_input", launch)

    await recover_conversation_queue()

    bound = await db.execute(
        select(ConversationRunInput.id, ConversationRunInput.run_id).where(
            ConversationRunInput.run_id.in_([job.child_run_id for job in jobs])
        )
    )
    by_run = {run_id: input_id for input_id, run_id in bound}
    # Only the three whose turn it is are looked at; the other two cost the sweep nothing.
    assert {call.args[0] for call in launch.await_args_list} == {
        by_run[job.child_run_id] for job in jobs[:3]
    }
    assert await _working(db, parent) == {job.child_run_id for job in jobs[:3]}


async def test_a_waiting_run_whose_parent_conversation_is_gone_is_handed_to_the_workers(
    db: AsyncSession, parent: Parent
) -> None:
    from sqlalchemy import delete

    jobs = await _many(db, parent, 4)
    orphan = jobs[3].child_run_id
    assert slots.is_parked((await _jobs(db))[orphan])
    await db.execute(delete(IndependentChatJob).where(IndependentChatJob.id == jobs[3].id))
    await db.commit()

    await slots.recover_waiting()

    assert orphan in await _claimable(db)


async def test_a_task_is_handed_over_after_its_job_ended_the_transactions_proof(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    """PostgreSQL only takes the capacity mutex; issuing the job (a savepoint) comes first."""
    from app.authz import organization_execution_locks
    from app.services import independent_job_runs

    taken: list[uuid.UUID] = []

    async def mutex(_db: AsyncSession, tenant_id: uuid.UUID) -> None:
        taken.append(tenant_id)

    monkeypatch.setattr(organization_execution_locks, "_run_capacity_mutex", mutex)
    monkeypatch.setattr(slots, "is_postgres", lambda _db: True)
    monkeypatch.setattr(independent_job_runs, "is_postgres", lambda _db: True)

    jobs = await _many(db, parent, 4)

    # Each start takes it once under the proof (the cap) and once after the job (the turn).
    assert taken == [OWNER.tenant_id] * 8
    assert await _working(db, parent) == {job.child_run_id for job in jobs[:3]}


async def test_waiting_runs_are_started_while_agent_inputs_are_switched_off(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import settings

    jobs = await _many(db, parent, 4)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    # The run ends on a path that hands out no turn itself (a stale sweep, a lost worker).
    await _end(db, jobs[0].child_run_id, "failed")

    await slots.recover_waiting()

    assert await _working(db, parent) == {job.child_run_id for job in jobs[1:4]}


async def test_follow_ups_to_finished_tasks_count_towards_the_cap(
    db: AsyncSession, parent: Parent, monkeypatch: pytest.MonkeyPatch
) -> None:
    _limit(monkeypatch, ASYNC_MAX_OPEN, 5)
    jobs = await _many(db, parent, 5)
    for job in jobs[:2]:
        await _finish(db, job.child_run_id)

    # Three are unfinished. Two follow-ups open the finished two again: five.
    for job in jobs[:2]:
        await service.update_task(db, parent.scope, job.id, "더 찾아봐", f"again-{job.id}")
        await db.commit()
    with pytest.raises(TaskRefused, match="5 tasks are unfinished"):
        async with db.begin_nested():
            await _start(db, parent, call="sixth")
    await db.commit()

    # The same call repeated is the follow-up it already sent, and another follow-up to a
    # task that is already open again opens nothing.
    _view, receipt, _stopped = await service.update_task(
        db, parent.scope, jobs[0].id, "더 찾아봐", f"again-{jobs[0].id}"
    )
    assert receipt.created is False
    await db.commit()
    _view, receipt, _stopped = await service.update_task(
        db, parent.scope, jobs[0].id, "표로 정리해", "one-more"
    )
    assert receipt.created is True
