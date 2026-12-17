"""The server submission of a retry wait racing the cancel API, cleanup, the target
check and a second job run on real PostgreSQL (2-A8, 2-A20, 2-A20c, 2-A20f).

The submission holds the conversation execution lock from ``find_or_reserve`` to its
commit and locks the wait row last, under the claim's lease token. Every path that takes
both locks takes the conversation first; the target check and the cleanup of an ended
target lock no conversation (2-5 lock order). Each test pauses one side inside its
transaction, after its locks, while the other side starts. The failed input, its run and
the retry command path are real; only the run start after the queue claim is left out.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import anyio
import pytest
from pydantic import JsonValue
from sqlalchemy import func, select, text, update

from app import scheduler_tool_connection_waits as job
from app.config import settings
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Tenant
from app.models.tool_connection_wait import ToolConnectionWait
from app.schemas.conversation_gate import WEB_PUBLISHED_KEY
from app.services import (
    ag_ui_server_submission,
    ag_ui_submission,
    conversation_run_queue_service,
    conversation_run_service,
)
from app.services import tool_connection_wait_cleanup as cleanup
from app.services import tool_connection_wait_worker as worker
from app.services import tool_connection_waits as wait_service
from app.services.tool_connection_wait_open import open_run_retry_wait
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _enqueue,
    _postgres_session_factory,
    _seed_conversation,
)
from tests.test_tool_connection_wait_submission_p10 import _server_run_id

pytestmark = pytest.mark.integration

_HOLD_SECONDS = 0.6
_BOUND_SECONDS = 10


class _Lane:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.sessions, self.engine = _postgres_session_factory()
        self.claims: list[uuid.UUID] = []
        self.claiming = True
        self.entered = anyio.Event()
        self.bound_reached: list[bool] = []
        self.holder = 0
        for module in (worker, job, cleanup):
            monkeypatch.setattr(module, "async_session", self.sessions)
        monkeypatch.setattr(worker, "dispatch_next_for_conversation", self._dispatch)
        monkeypatch.setattr(
            ag_ui_server_submission, "dispatch_next_for_conversation", self._dispatch
        )

    async def _dispatch(self, conversation_id: uuid.UUID) -> None:
        """The queue wake-up up to its claim; the run itself is not started."""
        if conversation_id != self.conversation_id or not self.claiming:
            return
        async with self.sessions() as db:
            claimed = await conversation_run_queue_service.claim_next_input(
                db, conversation_id=conversation_id, context=self.context
            )
            await db.commit()
        if claimed is not None:
            self.claims.append(claimed.input.id)

    def pause(
        self, module: Any, name: str, *, times: int = 1, until: tuple[anyio.Event, ...] = ()
    ) -> None:
        """``module.name`` returns, then holds its caller's transaction for ``_HOLD_SECONDS``
        and, with ``until``, until the racing steps set these events, so the race happens
        while it is open however slow the machine is. ``bound_reached`` records whether
        ``_BOUND_SECONDS`` ran out first: a step that must not wait for this transaction
        waited for it, or a step that must wait for it was not seen waiting. ``holder`` gets
        the process ID of the held transaction's database backend."""
        real = getattr(module, name)
        calls = {"left": times}

        async def pausing(*args: Any, **kwargs: Any) -> Any:
            result = await real(*args, **kwargs)
            if calls["left"] > 0:
                calls["left"] -= 1
                db = kwargs["db"] if "db" in kwargs else args[0]
                self.holder = await db.scalar(text("SELECT pg_backend_pid()"))
                self.entered.set()
                await anyio.sleep(_HOLD_SECONDS)
                if until:
                    with anyio.move_on_after(_BOUND_SECONDS) as bound:
                        for event in until:
                            await event.wait()
                    self.bound_reached.append(bound.cancelled_caught)
            return result

        self.monkeypatch.setattr(module, name, pausing)

    async def seed(self, **values: Any) -> uuid.UUID:
        """A failed chat input that is the conversation's latest run, held by a retry wait."""
        self.user_id, agent_id, self.conversation_id = await _seed_conversation(self.sessions)
        self.agent_id = agent_id
        self.context = unit_context(self.user_id)
        self.failed_id = await _enqueue(
            self.sessions,
            user_id=self.user_id,
            conversation_id=self.conversation_id,
            request_id="failed",
        )
        async with self.sessions() as db:
            claimed = await conversation_run_queue_service.claim_next_input(
                db, conversation_id=self.conversation_id, context=self.context
            )
            assert claimed is not None and claimed.input.id == self.failed_id
            self.monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
            self.monkeypatch.setattr(settings, "tool_connection_wait_enabled", True)
            await conversation_run_service.transition_run(
                db, claimed.run, "failed", pending_connection=True
            )
            wait_id = await open_run_retry_wait(
                db,
                context=self.context,
                conversation=await db.get_one(
                    Conversation, self.conversation_id, with_for_update=True
                ),
                run=claimed.run,
                items=[{"reason": "missing", "resource_type": "tool", "required": True}],
            )
            assert wait_id is not None
            claimed.input.status = "failed"
            wait = await db.get_one(ToolConnectionWait, wait_id)
            for key, value in {"status": "continuing", **values}.items():
                setattr(wait, key, value)
            await db.commit()
            self.wait_id = wait.id
        return wait.id

    def claimed(self, token: uuid.UUID) -> worker.ClaimedWait:
        return worker.ClaimedWait(
            id=self.wait_id,
            token=token,
            seq=0,
            status="continuing",
            target_kind="retry",
            tenant_id=TEST_TENANT_ID,
            conversation_id=self.conversation_id,
            user_id=self.user_id,
            input_id=self.failed_id,
            source_run_id=None,
            requirements=(),
        )

    async def submit(self, token: uuid.UUID) -> None:
        async with self.sessions() as db:
            await worker.submit_continuation(db, self.context, self.claimed(token), token)

    async def cancel(self, pid: list[int] | None = None) -> wait_service.CanceledWait:
        """``pid`` receives the process ID of the cancel's database backend."""
        async with self.sessions() as db:
            if pid is not None:
                pid.append(await db.scalar(text("SELECT pg_backend_pid()")))
            canceled = await wait_service.cancel_wait(
                db,
                context=self.context,
                conversation_id=self.conversation_id,
                wait_id=self.wait_id,
            )
            await db.commit()
            return canceled

    async def wait(self, wait_id: uuid.UUID | None = None) -> ToolConnectionWait:
        async with self.sessions() as db:
            row = await db.get(ToolConnectionWait, wait_id or self.wait_id)
            assert row is not None
            return row

    async def receipts(self) -> list[str]:
        async with self.sessions() as db:
            return list(
                await db.scalars(
                    select(AgUiCommandReceipt.public_run_id).where(
                        AgUiCommandReceipt.conversation_id == self.conversation_id
                    )
                )
            )

    async def retries(self) -> list[uuid.UUID]:
        async with self.sessions() as db:
            return list(
                await db.scalars(
                    select(ConversationRunInput.id).where(
                        ConversationRunInput.conversation_id == self.conversation_id,
                        ConversationRunInput.id != self.failed_id,
                    )
                )
            )


def _leased(seconds: int = 60) -> dict[str, Any]:
    token = uuid.uuid4()
    return {"lease_token": token, "lease_until": utc_now_naive() + timedelta(seconds=seconds)}


async def _candidates(lane: _Lane) -> list[cleanup.EndingWait]:
    async with lane.sessions() as db:
        return await cleanup.cleanup_candidates(db, TEST_TENANT_ID, limit=1000)


@pytest.mark.asyncio
async def test_a_cancel_during_the_submission_waits_and_finds_it_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2-A20, 2-A20c (submission first): the cancel waits for the submission's commit and
    answers with the released wait. The cleanup meanwhile leaves the continuing wait,
    though it expired and its lease ran out (a submission that outlives its lease)."""
    lane = _Lane(monkeypatch)
    try:
        lease = _leased(seconds=-1)
        await lane.seed(**lease, expires_at=utc_now_naive() - timedelta(seconds=1))
        cancel_blocked = anyio.Event()
        cleaned = anyio.Event()
        lane.pause(ag_ui_submission, "accept_start", until=(cancel_blocked, cleaned))
        canceled: list[wait_service.CanceledWait] = []
        cancel_pid: list[int] = []
        candidates: list[uuid.UUID] = []
        cleaned_before_commit: list[bool] = []
        submitted = anyio.Event()

        async def submission() -> None:
            await lane.submit(lease["lease_token"])
            submitted.set()

        async def cancel_during_it() -> None:
            await lane.entered.wait()
            canceled.append(await lane.cancel(cancel_pid))

        async def watch_the_cancel() -> None:
            await lane.entered.wait()
            async with lane.sessions() as db:
                while not submitted.is_set():
                    if cancel_pid and await db.scalar(
                        text("SELECT :holder = ANY(pg_blocking_pids(:pid))"),
                        {"holder": lane.holder, "pid": cancel_pid[0]},
                    ):
                        cancel_blocked.set()
                        return
                    await anyio.sleep(0.01)

        async def cleanup_during_it() -> None:
            await lane.entered.wait()
            candidates.extend(ending.id for ending in await _candidates(lane))
            await cleanup.clean_up_waits(TEST_TENANT_ID)
            cleaned_before_commit.append(not submitted.is_set())
            cleaned.set()

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(submission)
                task_group.start_soon(cancel_during_it)
                task_group.start_soon(watch_the_cancel)
                task_group.start_soon(cleanup_during_it)

        done = await lane.wait()
        assert (done.status, done.continuation) == ("released", "retry_submitted")
        assert canceled == [wait_service.CanceledWait("retry", ended=False, executable=True)]
        assert cancel_blocked.is_set()
        assert lane.wait_id not in candidates
        assert lane.bound_reached == [False]
        assert cleaned_before_commit == [True]
        assert await lane.receipts() == [_server_run_id(lane.wait_id)]
        assert await lane.retries() == [done.continuation_input_id]
        assert lane.claims == [done.continuation_input_id]
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_a_cancel_committed_first_rolls_the_submission_back(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2-A20, 2-A20c (cancel first): no 409; the wait is canceled and no receipt or
    input is left behind."""
    lane = _Lane(monkeypatch)
    try:
        lease = _leased()
        await lane.seed(**lease)
        lane.pause(cleanup, "lock_owned_conversation")
        canceled: list[wait_service.CanceledWait] = []

        async def cancel() -> None:
            canceled.append(await lane.cancel())

        async def submission_during_it() -> None:
            await lane.entered.wait()
            await lane.submit(lease["lease_token"])

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(cancel)
                task_group.start_soon(submission_during_it)

        assert canceled == [wait_service.CanceledWait("retry", ended=True, executable=True)]
        assert (await lane.wait()).status == "canceled"
        assert await lane.receipts() == []
        assert await lane.retries() == []
        assert lane.claims == []
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_the_protection_check_does_not_wait_for_a_submission(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2-A20f: the check job's target check of another wait of the conversation (its
    protection judgement included) runs while the submission holds the conversation lock,
    without waiting for it or a deadlock; the submission ends released, not as an
    unclassified error. The released input's queue wake-up claims nothing here: its claim
    would wait for the conversation lock."""
    lane = _Lane(monkeypatch)
    try:
        lease = _leased()
        await lane.seed(**lease)
        other_input = await _enqueue(
            lane.sessions,
            user_id=lane.user_id,
            conversation_id=lane.conversation_id,
            request_id="behind",
        )
        async with lane.sessions() as db:
            other = ToolConnectionWait(
                tenant_id=TEST_TENANT_ID,
                org_id=TEST_ORG_ID,
                conversation_id=lane.conversation_id,
                agent_id=lane.agent_id,
                user_id=lane.user_id,
                target_kind="input",
                input_id=other_input,
                requirements=[],
                status="verifying",
            )
            db.add(other)
            await db.commit()
            other_id = other.id
        lane.claiming = False
        checked = anyio.Event()
        lane.pause(ag_ui_submission, "accept_start", until=(checked,))
        checked_during_hold: list[bool] = []
        submitted = anyio.Event()

        async def submission() -> None:
            await lane.submit(lease["lease_token"])
            submitted.set()

        async def check_during_it() -> None:
            await lane.entered.wait()
            async with lane.sessions() as db:
                claimed = await worker.claim_due_waits(db, TEST_TENANT_ID, limit=1000)
            [mine] = [item for item in claimed if item.id == other_id]
            await worker.process_claimed_wait(mine)
            checked_during_hold.append(not submitted.is_set())
            checked.set()

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(submission)
                task_group.start_soon(check_during_it)

        assert lane.bound_reached == [False]
        assert checked_during_hold == [True]
        assert (await lane.wait(other_id)).status == "released"
        done = await lane.wait()
        assert (done.status, done.continuation) == ("released", "retry_submitted")
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_a_second_claim_after_the_lease_ran_out_submits_the_retry_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """2-A8: the first submission outlives its lease (as a process that stopped after the
    ``continuing`` commit would); the next claim submits the same command, under the same
    run ID, and the retry is claimed once: two runs, the failed one and the retry."""
    lane = _Lane(monkeypatch)
    try:
        await lane.seed(available_at=utc_now_naive() - timedelta(seconds=1))
        reclaimed = anyio.Event()
        lane.pause(ag_ui_submission, "accept_start", until=(reclaimed,))
        tokens: list[uuid.UUID] = []

        async def claim() -> worker.ClaimedWait:
            async with lane.sessions() as db:
                claimed = await worker.claim_due_waits(db, TEST_TENANT_ID, limit=1000)
            [mine] = [item for item in claimed if item.id == lane.wait_id]
            tokens.append(mine.token)
            return mine

        async def first_job() -> None:
            await worker.process_claimed_wait(await claim())

        async def second_job_after_the_lease() -> None:
            await lane.entered.wait()
            async with lane.sessions() as db:
                await db.execute(
                    update(ToolConnectionWait)
                    .where(ToolConnectionWait.id == lane.wait_id)
                    .values(lease_until=utc_now_naive() - timedelta(seconds=1))
                )
                await db.commit()
            mine = await claim()
            reclaimed.set()
            await worker.process_claimed_wait(mine)

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(first_job)
                task_group.start_soon(second_job_after_the_lease)

        assert lane.bound_reached == [False]
        done = await lane.wait()
        assert len(set(tokens)) == 2
        assert (done.status, done.continuation, done.submit_failures) == (
            "released",
            "retry_submitted",
            1,
        )
        assert await lane.receipts() == [_server_run_id(lane.wait_id)]
        assert await lane.retries() == [done.continuation_input_id]
        assert lane.claims == [done.continuation_input_id]
        async with lane.sessions() as db:
            runs = await db.scalar(
                select(func.count())
                .select_from(ConversationRun)
                .where(ConversationRun.conversation_id == lane.conversation_id)
            )
        assert runs == 2
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
@pytest.mark.parametrize("mark", ["abc", 2], ids=["text", "number"])
async def test_a_publication_mark_that_is_not_a_boolean_does_not_stop_the_job(
    monkeypatch: pytest.MonkeyPatch, mark: JsonValue
) -> None:
    """2-A20g (the cycle does not fail every time), for every company: the selection of
    the companies with due waits reads the web publication mark without a cast, so one
    company's malformed mark stops no company's checks, and that company's waiting web
    chat waits end superseded (the gate refuses its stale policy). The seeded wait expires
    before the company's other waits, so it is among the cycle's first candidates."""
    lane = _Lane(monkeypatch)

    async def leader() -> bool:
        return True

    monkeypatch.setattr(job, "scheduler_leader_is_healthy", leader)
    monkeypatch.setattr(job, "_last_tenant", None)
    try:
        await lane.seed(status="waiting", expires_at=utc_now_naive() + timedelta(minutes=5))
        async with lane.sessions() as db:
            tenant = await db.get_one(Tenant, TEST_TENANT_ID)
            saved = dict(tenant.settings or {})
            tenant.settings = {**saved, WEB_PUBLISHED_KEY: mark}
            await db.commit()
        try:
            await job.check_due_tool_connection_waits()
        finally:
            async with lane.sessions() as db:
                tenant = await db.get_one(Tenant, TEST_TENANT_ID)
                tenant.settings = saved
                await db.commit()

        assert (await lane.wait()).status == "superseded"
    finally:
        await lane.engine.dispose()
