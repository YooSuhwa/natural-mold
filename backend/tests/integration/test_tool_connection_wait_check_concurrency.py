"""Check requests and check-job runs racing on one wait (2-A2, 2-A3).

Check requests lock only wait rows and the check itself runs outside any row lock
(2-5), so requests from the OAuth callback, a binding save and the card's check call
never wait for a running check, and two job runs never continue the same wait twice.
The requirement check is stubbed as resolved; the claim, the finish, the wake-up claim
of the queue and the run binding are real.
"""

from __future__ import annotations

import time
import uuid
from typing import Any

import anyio
import pytest
from sqlalchemy import func, select

from app import scheduler_tool_connection_waits as job
from app.models.conversation_run import ConversationRun
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import conversation_run_queue_service
from app.services import tool_connection_wait_worker as worker
from app.services.tool_connection_waits import request_checks, request_checks_after_change
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _enqueue,
    _postgres_session_factory,
    _seed_conversation,
)

pytestmark = pytest.mark.integration

_HOLD_SECONDS = 0.5


class _Lane:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.sessions, self.engine = _postgres_session_factory()
        self.dispatched: list[uuid.UUID] = []
        self.checks: list[uuid.UUID] = []
        self.unresolved_first = False
        self.entered = anyio.Event()
        monkeypatch.setattr(worker, "async_session", self.sessions)
        monkeypatch.setattr(job, "async_session", self.sessions)
        monkeypatch.setattr(job, "_last_tenant", None)
        monkeypatch.setattr(job, "scheduler_leader_is_healthy", self._healthy)
        monkeypatch.setattr(worker, "current_requirements", self._resolved)
        monkeypatch.setattr(worker, "dispatch_next_for_conversation", self._dispatch)

    async def _healthy(self) -> bool:
        return True

    async def _resolved(self, _db: Any, _context: Any, claimed: Any) -> worker.CheckOutcome:
        if claimed.id != self.wait_id:
            return worker.CheckOutcome()  # the lane is shared: another test's leftover
        self.checks.append(claimed.id)
        self.entered.set()
        await anyio.sleep(_HOLD_SECONDS)
        if self.unresolved_first and len(self.checks) == 1:
            # The check read the state from before the callback's commit.
            return worker.CheckOutcome(remaining=({"reason": "missing"},), open=1)
        return worker.CheckOutcome()

    async def _dispatch(self, conversation_id: uuid.UUID) -> None:
        """The queue wake-up up to its claim; the run itself is not started."""
        self.dispatched.append(conversation_id)
        if conversation_id != self.conversation_id:
            return
        async with self.sessions() as db:
            claimed = await conversation_run_queue_service.claim_next_input(
                db, conversation_id=conversation_id, context=unit_context(self.user_id)
            )
            await db.commit()
        assert claimed is not None

    async def seed(self) -> tuple[uuid.UUID, uuid.UUID]:
        self.user_id, agent_id, conversation_id = await _seed_conversation(self.sessions)
        self.conversation_id = conversation_id
        input_id = await _enqueue(
            self.sessions,
            user_id=self.user_id,
            conversation_id=conversation_id,
            request_id="waiting",
        )
        async with self.sessions() as db:
            wait = ToolConnectionWait(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                conversation_id=conversation_id,
                agent_id=agent_id,
                user_id=self.user_id,
                target_kind="input",
                input_id=input_id,
                requirements=[],
                status="waiting",
            )
            db.add(wait)
            await db.commit()
            self.wait_id = wait.id
            return conversation_id, wait.id

    async def after_change(self) -> None:
        """The OAuth callback and binding save path (D6)."""
        async with self.sessions() as db:
            await request_checks_after_change(
                db,
                tenant_id=TEST_TENANT_ID,
                credential_id=uuid.uuid4(),
                user_id=self.user_id,
                org_id=TEST_ORG_ID,
            )

    async def check_call(self, wait_id: uuid.UUID) -> None:
        """The card's check call."""
        async with self.sessions() as db:
            await request_checks(db, {wait_id})
            await db.commit()

    async def wait(self, wait_id: uuid.UUID) -> ToolConnectionWait:
        async with self.sessions() as db:
            row = await db.get(ToolConnectionWait, wait_id)
            assert row is not None
            return row

    async def runs(self, conversation_id: uuid.UUID) -> int:
        async with self.sessions() as db:
            return int(
                await db.scalar(
                    select(func.count())
                    .select_from(ConversationRun)
                    .where(ConversationRun.conversation_id == conversation_id)
                )
                or 0
            )


@pytest.mark.asyncio
async def test_concurrent_check_requests_and_two_job_runs_continue_the_input_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2-A2."""
    lane = _Lane(monkeypatch)
    try:
        conversation_id, wait_id = await lane.seed()
        with anyio.fail_after(10):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(lane.after_change)  # the OAuth callback
                task_group.start_soon(lane.after_change)  # a binding save
                task_group.start_soon(lane.check_call, wait_id)
        asked = await lane.wait(wait_id)
        assert (asked.status, asked.check_seq) == ("verifying", 3)

        async def run_during_the_check() -> None:
            await lane.entered.wait()
            await job.check_due_tool_connection_waits()

        with anyio.fail_after(10):
            async with anyio.create_task_group() as task_group:
                # Two runs claim at once, and a third starts while the check is running.
                task_group.start_soon(job.check_due_tool_connection_waits)
                task_group.start_soon(job.check_due_tool_connection_waits)
                task_group.start_soon(run_during_the_check)
            # A late run finds nothing left to do.
            await job.check_due_tool_connection_waits()

        done = await lane.wait(wait_id)
        assert (done.status, done.continuation) == ("released", "dispatched")
        assert len(lane.checks) == 1
        assert lane.dispatched.count(conversation_id) == 1
        assert await lane.runs(conversation_id) == 1
        assert done.continuation_run_id is not None
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_a_check_request_during_a_running_check_does_not_wait_for_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2-A3: the request finishes at once; the stale unresolved result it raced does not
    send the wait back to waiting, and the next check releases it."""
    lane = _Lane(monkeypatch)
    lane.unresolved_first = True
    try:
        conversation_id, wait_id = await lane.seed()
        await lane.check_call(wait_id)
        took: list[float] = []

        async def request_during_the_check() -> None:
            await lane.entered.wait()
            started = time.monotonic()
            await lane.after_change()
            took.append(time.monotonic() - started)

        with anyio.fail_after(10):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(job.check_due_tool_connection_waits)
                task_group.start_soon(request_during_the_check)

        # A request waiting for the check would take the whole hold; a free one is quick.
        assert took and took[0] < _HOLD_SECONDS / 4
        raced = await lane.wait(wait_id)
        assert (raced.status, raced.check_seq) == ("verifying", 2)
        assert (raced.lease_token, raced.lease_until) == (None, None)
        assert lane.dispatched.count(conversation_id) == 0

        with anyio.fail_after(10):
            await job.check_due_tool_connection_waits()
        done = await lane.wait(wait_id)
        assert done.status == "released"
        assert len(lane.checks) == 2
        assert lane.dispatched.count(conversation_id) == 1
    finally:
        await lane.engine.dispose()
