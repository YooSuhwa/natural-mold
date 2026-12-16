"""Checkpoint waits on real PostgreSQL (3-1, 3-2; 3-A1, 3-A2, 3-A18, 3-A19).

The run pauses on real graph interrupts in an in-memory checkpointer; the database is a
disposable PostgreSQL lane. The recording, the check job, the server's resume command and
its acceptance, the user's own answer and the cancel API are real; the requirement check
is stubbed (``_Lane.connected``) and the launch of an accepted resume run is a spy.

Every path that takes both locks takes the conversation execution lock before the wait
row (2-5). Each race pauses one side inside its transaction, after its first lock, while
the other side starts, and watches the other side wait for it (``pg_blocking_pids``).
"""

from __future__ import annotations

import uuid
from typing import Any

import anyio
import pytest
from ag_ui.core import RunAgentInput
from fastapi import HTTPException, Request
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from sqlalchemy import select, text

from app import scheduler_tool_connection_waits as job
from app.agent_runtime import checkpointer
from app.config import settings
from app.dependencies import CurrentUser
from app.exceptions import AppError
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import (
    ag_ui_accept_resume,
    ag_ui_server_submission,
    ag_ui_submission,
    conversation_run_service,
)
from app.services import ag_ui_deferred_delivery as delivery
from app.services import tool_connection_wait_cleanup as cleanup
from app.services import tool_connection_wait_open as wait_open
from app.services import tool_connection_wait_worker as worker
from app.services import tool_connection_waits as wait_service
from app.tenancy.checkpoint_audit import run_configurable
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _postgres_session_factory,
    _seed_conversation,
)
from tests.test_ag_ui_pending_checkpoint import Answers, ask
from tests.test_tool_connection_wait_submission_p10 import _server_run_id

pytestmark = pytest.mark.integration

_HOLD_SECONDS = 0.6
_BOUND_SECONDS = 10
_FLAGS = (
    "tool_connection_card_enabled",
    "tool_connection_wait_enabled",
    "tool_connection_runtime_enabled",
)


def _auth(request: str = "auth-request-a", attempt: int = 1) -> dict[str, Any]:
    item = {
        "resource_type": "mcp_server",
        "resource_id": str(uuid.UUID(int=7)),
        "resource_name": "Docs",
        "tool_names": ["search_docs"],
        "credential_id": None,
        "fixable_by": "me",
        "connect": {"kind": "oauth"},
    }
    return {
        "type": "auth_required",
        "reason": "auth_needed",
        "items": [item],
        "allowed_decisions": ["respond"],
        "auth_request_id": request,
        "attempt": attempt,
    }


def _retry(interrupt_id: str, attempt: int = 1) -> dict[str, Any]:
    decision = {"type": "respond", "message": "retry", "attempt": attempt}
    return {"interruptId": interrupt_id, "status": "resolved", "payload": {"decisions": [decision]}}


class _Lane:
    wait_id: uuid.UUID

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.sessions, self.engine = _postgres_session_factory()
        self.saver = InMemorySaver()
        self.connected = True
        self.entered = anyio.Event()
        self.bound_reached: list[bool] = []
        self.holder = 0
        self.launched: list[uuid.UUID] = []
        for flag in _FLAGS:
            monkeypatch.setattr(settings, flag, True)
        for module in (worker, job, cleanup, wait_open):
            monkeypatch.setattr(module, "async_session", self.sessions)
        monkeypatch.setattr(checkpointer, "_checkpointer", self.saver)
        monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: self.saver)
        monkeypatch.setattr(worker, "current_requirements", self._requirements)
        monkeypatch.setattr(worker, "dispatch_next_for_conversation", self._wake)
        monkeypatch.setattr(ag_ui_server_submission, "dispatch_next_for_conversation", self._wake)
        monkeypatch.setattr(delivery, "dispatch_ag_ui_run", self._launch)
        monkeypatch.setattr(ag_ui_submission, "runs_on_worker", self._no_worker)
        monkeypatch.setattr(job, "scheduler_leader_is_healthy", self._healthy)
        monkeypatch.setattr(job, "_last_tenant", None)

    async def _requirements(
        self, _db: Any, _context: Any, claimed: worker.ClaimedWait
    ) -> worker.CheckOutcome:
        """The stored requirements, all resolved while ``connected``."""
        if self.connected:
            return worker.CheckOutcome()
        remaining = tuple(dict(item) for item in claimed.requirements)
        return worker.CheckOutcome(remaining=remaining, open=len(remaining))

    async def _wake(self, conversation_id: uuid.UUID) -> None:
        return None

    async def _launch(self, run_id: uuid.UUID) -> None:
        self.launched.append(run_id)

    async def _no_worker(self, *_args: Any) -> bool:
        return False

    async def _healthy(self) -> bool:
        return True

    def pause(
        self, module: Any, name: str, *, times: int = 1, until: tuple[anyio.Event, ...] = ()
    ) -> None:
        """``module.name`` returns, then holds its caller's transaction for ``_HOLD_SECONDS``
        and, with ``until``, until the racing steps set these events. ``bound_reached``
        records whether ``_BOUND_SECONDS`` ran out first; ``holder`` gets the process ID of
        the held transaction's database backend."""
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

    async def seed(self, *payloads: dict[str, Any]) -> list[str]:
        """A web chat run interrupted on ``payloads``, asked in one step; their ids."""
        self.user_id, self.agent_id, self.conversation_id = await _seed_conversation(self.sessions)
        self.context = unit_context(self.user_id)
        async with self.sessions() as db:
            run = await conversation_run_service.create_run(
                db,
                conversation_id=self.conversation_id,
                agent_id=self.agent_id,
                context=self.context,
                source="chat",
                input_preview="search the docs",
            )
            run.run_source = "CHAT"
            await conversation_run_service.transition_run(
                db, run, "running", worker_instance_id="checkpoint-lane"
            )
            await db.commit()
            self.run_id = run.id
        builder = StateGraph(Answers)
        for index, payload in enumerate(payloads):
            name = f"ask_{index}"
            builder.add_node(name, ask(payload)).add_edge(START, name).add_edge(name, END)
        graph = builder.compile(checkpointer=self.saver)
        config: RunnableConfig = {
            "configurable": run_configurable(str(self.conversation_id), self.run_id, TEST_TENANT_ID)
        }
        paused = await graph.ainvoke({"answers": []}, config)
        ids = [item.id for item in paused["__interrupt__"]]
        async with self.sessions() as db:
            run = await db.get_one(ConversationRun, self.run_id)
            await conversation_run_service.transition_run(
                db, run, "interrupted", interrupt_id=ids[0]
            )
            await db.commit()
        return ids

    async def record(self) -> uuid.UUID | None:
        return await wait_open.record_checkpoint_wait(self.run_id, self.context)

    async def connect(self) -> None:
        """The user connects: the credential change asks for a check of the wait (D6)."""
        async with self.sessions() as db:
            await wait_service.request_checks(db, {self.wait_id})
            await db.commit()

    async def claim(self) -> worker.ClaimedWait:
        async with self.sessions() as db:
            claimed = await worker.claim_due_waits(db, TEST_TENANT_ID, limit=1000)
        [mine] = [item for item in claimed if item.id == self.wait_id]
        return mine

    async def finish(self, claimed: worker.ClaimedWait) -> uuid.UUID | None:
        async with self.sessions() as db:
            return await worker.finish_check(db, claimed, worker.CheckOutcome())

    async def continuing(self) -> tuple[worker.ClaimedWait, uuid.UUID]:
        """Once connected, the check job claims the wait and finds it so: ``continuing``."""
        await self.connect()
        claimed = await self.claim()
        token = await self.finish(claimed)
        assert token is not None
        return claimed, token

    async def submit(self, claimed: worker.ClaimedWait, token: uuid.UUID) -> None:
        async with self.sessions() as db:
            await worker.submit_continuation(db, self.context, claimed, token)

    async def answer(self, *entries: dict[str, Any]) -> int:
        """The user's answer from the run's card; 200, or the refusal's status."""
        body: dict[str, object] = {
            "threadId": str(self.conversation_id),
            "runId": "card-answer",
            "protocolVersion": "1.0",
            "messages": [],
            "resume": list(entries),
        }
        async with self.sessions() as db:
            conversation = await db.get_one(Conversation, self.conversation_id)
            try:
                await ag_ui_submission.submit_ag_ui_run(
                    db,
                    request=Request({"type": "http", "headers": []}),
                    context=self.context,
                    user=CurrentUser(id=self.user_id, email="lane@test.local", name="Lane"),
                    conversation=conversation,
                    run_input=RunAgentInput.model_validate(body),
                )
            except HTTPException as error:
                return error.status_code
            except AppError as error:
                return error.status
        return 200

    async def cancel(self) -> wait_service.CanceledWait:
        async with self.sessions() as db:
            canceled = await wait_service.cancel_wait(
                db,
                context=self.context,
                conversation_id=self.conversation_id,
                wait_id=self.wait_id,
            )
            await db.commit()
            return canceled

    async def watch(self, blocked: anyio.Event, done: anyio.Event) -> None:
        """Set ``blocked`` once a backend waits for the held transaction."""
        await self.entered.wait()
        async with self.sessions() as db:
            while not done.is_set():
                if await db.scalar(
                    text(
                        "SELECT count(*) FROM pg_locks WHERE NOT granted"
                        " AND :holder = ANY(pg_blocking_pids(pid))"
                    ),
                    {"holder": self.holder},
                ):
                    blocked.set()
                    return
                await anyio.sleep(0.01)

    async def wait(self) -> ToolConnectionWait:
        async with self.sessions() as db:
            return await db.get_one(ToolConnectionWait, self.wait_id)

    async def waits(self) -> list[uuid.UUID]:
        async with self.sessions() as db:
            return list(
                await db.scalars(
                    select(ToolConnectionWait.id).where(
                        ToolConnectionWait.source_run_id == self.run_id
                    )
                )
            )

    async def resume_runs(self) -> list[ConversationRun]:
        async with self.sessions() as db:
            return list(
                await db.scalars(
                    select(ConversationRun).where(ConversationRun.parent_run_id == self.run_id)
                )
            )

    async def receipts(self) -> list[str]:
        async with self.sessions() as db:
            return list(
                await db.scalars(
                    select(AgUiCommandReceipt.public_run_id).where(
                        AgUiCommandReceipt.conversation_id == self.conversation_id
                    )
                )
            )


async def _recorded(lane: _Lane, *payloads: dict[str, Any]) -> list[str]:
    ids = await lane.seed(*payloads)
    wait_id = await lane.record()
    assert wait_id is not None
    lane.wait_id = wait_id
    return ids


@pytest.mark.asyncio
async def test_the_check_job_resumes_the_interrupted_run_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-A1: an interrupted web chat run, its wait, the check job: the first check finds no
    connection and waits; once connected, one resume run, the original run's child with
    the AG-UI projection version; the next job run resumes nothing more."""
    lane = _Lane(monkeypatch)
    try:
        [asked] = await _recorded(lane, _auth())
        lane.connected = False

        await job.check_due_tool_connection_waits()

        assert (await lane.wait()).status == "waiting"
        assert await lane.resume_runs() == []
        lane.connected = True
        async with lane.sessions() as db:
            await wait_service.request_checks(db, {lane.wait_id})
            await db.commit()

        await job.check_due_tool_connection_waits()
        await job.check_due_tool_connection_waits()

        [resumed] = await lane.resume_runs()
        done = await lane.wait()
        assert (done.status, done.continuation, done.continuation_run_id) == (
            "released",
            "resumed",
            resumed.id,
        )
        assert (resumed.source, resumed.parent_run_id) == ("resume", lane.run_id)
        assert (resumed.metadata_json or {})["ag_ui_projection_version"] == "1"
        assert (resumed.metadata_json or {})["resume_decisions"] == [
            {"interrupt_id": asked, "kind": "auth_required", "decision": "retry", "attempt": 1}
        ]
        assert await lane.receipts() == [_server_run_id(lane.wait_id)]
        assert lane.launched == [resumed.id]
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_two_recordings_of_one_run_keep_one_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    """3-A2: the run's two auth interrupts are one wait. A second recording waits on the
    conversation lock for the first, then finds its wait and takes the slots; one resume."""
    lane = _Lane(monkeypatch)
    try:
        await lane.seed(_auth(), _auth("auth-request-b"))
        second_blocked = anyio.Event()
        finished = anyio.Event()
        lane.pause(wait_open, "open_checkpoint_wait", until=(second_blocked,))
        recorded: list[uuid.UUID | None] = []

        async def first() -> None:
            recorded.append(await lane.record())

        async def second() -> None:
            await lane.entered.wait()
            recorded.append(await lane.record())
            finished.set()

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(first)
                task_group.start_soon(second)
                task_group.start_soon(lane.watch, second_blocked, finished)

        assert second_blocked.is_set() and lane.bound_reached == [False]
        [wait_id] = await lane.waits()
        assert recorded == [wait_id, wait_id]
        lane.wait_id = wait_id
        assert len((await lane.wait()).slots or []) == 2
        await lane.connect()
        await job.check_due_tool_connection_waits()
        assert len(await lane.resume_runs()) == 1
        assert await lane.receipts() == [_server_run_id(wait_id)]
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_a_direct_answer_after_the_server_resume_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-A19 (server first): the user's answer waits on the conversation lock for the
    server's resume and then finds the run answered; one resume run, the wait released."""
    lane = _Lane(monkeypatch)
    try:
        [asked] = await _recorded(lane, _auth())
        claimed, token = await lane.continuing()
        user_blocked = anyio.Event()
        submitted = anyio.Event()
        lane.pause(ag_ui_accept_resume, "accept_resume", until=(user_blocked,))
        answered: list[int] = []

        async def server() -> None:
            await lane.submit(claimed, token)
            submitted.set()

        async def user() -> None:
            await lane.entered.wait()
            answered.append(await lane.answer(_retry(asked)))

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(server)
                task_group.start_soon(user)
                task_group.start_soon(lane.watch, user_blocked, submitted)

        assert user_blocked.is_set() and lane.bound_reached == [False]
        assert answered == [409]
        [resumed] = await lane.resume_runs()
        done = await lane.wait()
        assert (done.status, done.continuation, done.continuation_run_id) == (
            "released",
            "resumed",
            resumed.id,
        )
        assert await lane.receipts() == [_server_run_id(lane.wait_id)]
        assert lane.launched == [resumed.id]
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_the_server_resume_after_a_direct_answer_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-A19 (user first): the server's resume of the ``continuing`` wait waits on the
    conversation lock for the user's answer and is then refused; one resume run, the
    user's, and the wait superseded."""
    lane = _Lane(monkeypatch)
    try:
        [asked] = await _recorded(lane, _auth())
        claimed, token = await lane.continuing()
        server_blocked = anyio.Event()
        answered_event = anyio.Event()
        lane.pause(ag_ui_accept_resume, "accept_resume", until=(server_blocked,))
        answered: list[int] = []

        async def user() -> None:
            answered.append(await lane.answer(_retry(asked)))
            answered_event.set()

        async def server() -> None:
            await lane.entered.wait()
            await lane.submit(claimed, token)

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(user)
                task_group.start_soon(server)
                task_group.start_soon(lane.watch, server_blocked, answered_event)

        assert server_blocked.is_set() and lane.bound_reached == [False]
        assert answered == [200]
        [resumed] = await lane.resume_runs()
        assert (await lane.wait()).status == "superseded"
        assert await lane.receipts() == ["card-answer"]
        assert lane.launched == [resumed.id]
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_a_direct_answer_ends_a_verifying_wait_before_its_check_finishes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-A19 (user first, ``verifying``): the user's answer supersedes the wait under the
    conversation lock; the check finishing meanwhile waits for that commit and then finds
    the wait no longer its claim, so the server submits nothing."""
    lane = _Lane(monkeypatch)
    try:
        [asked] = await _recorded(lane, _auth())
        await lane.connect()
        claimed = await lane.claim()
        check_blocked = anyio.Event()
        answered_event = anyio.Event()
        lane.pause(ag_ui_accept_resume, "accept_resume", until=(check_blocked,))
        answered: list[int] = []
        tokens: list[uuid.UUID | None] = []

        async def user() -> None:
            answered.append(await lane.answer(_retry(asked)))
            answered_event.set()

        async def check() -> None:
            await lane.entered.wait()
            tokens.append(await lane.finish(claimed))

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(user)
                task_group.start_soon(check)
                task_group.start_soon(lane.watch, check_blocked, answered_event)

        assert check_blocked.is_set() and lane.bound_reached == [False]
        assert (answered, tokens) == ([200], [None])
        assert (await lane.wait()).status == "superseded"
        assert len(await lane.resume_runs()) == 1
        assert await lane.receipts() == ["card-answer"]
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_a_cancel_holding_the_conversation_makes_the_server_resume_wait(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-A18, 2-5 lock order (cancel first): the cancel takes the conversation lock before
    anything of the wait; the server's resume of the ``continuing`` wait waits for it and
    is then refused. The run is answered with the cancel once; the wait ends canceled."""
    lane = _Lane(monkeypatch)
    try:
        [asked] = await _recorded(lane, _auth())
        claimed, token = await lane.continuing()
        server_blocked = anyio.Event()
        canceled_event = anyio.Event()
        lane.pause(cleanup, "lock_conversation_first", until=(server_blocked,))
        canceled: list[wait_service.CanceledWait] = []

        async def cancel() -> None:
            canceled.append(await lane.cancel())
            canceled_event.set()

        async def server() -> None:
            await lane.entered.wait()
            await lane.submit(claimed, token)

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(cancel)
                task_group.start_soon(server)
                task_group.start_soon(lane.watch, server_blocked, canceled_event)

        assert server_blocked.is_set() and lane.bound_reached == [False]
        assert canceled == [wait_service.CanceledWait("checkpoint", ended=True, executable=True)]
        assert (await lane.wait()).status == "canceled"
        [resumed] = await lane.resume_runs()
        assert (resumed.metadata_json or {})["resume_decisions"] == [
            {"interrupt_id": asked, "kind": "auth_required", "decision": "cancel", "attempt": 1}
        ]
        assert await lane.receipts() == [_server_run_id(lane.wait_id)]
        assert lane.launched == [resumed.id]
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_a_cancel_during_the_server_resume_waits_and_finds_the_wait_released(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """3-A18, 2-5 lock order (resume first): the cancel waits on the conversation lock the
    server's resume holds, without a deadlock, and answers with the released wait; the
    run is resumed once and not canceled."""
    lane = _Lane(monkeypatch)
    try:
        await _recorded(lane, _auth())
        claimed, token = await lane.continuing()
        cancel_blocked = anyio.Event()
        submitted = anyio.Event()
        lane.pause(ag_ui_accept_resume, "accept_resume", until=(cancel_blocked,))
        canceled: list[wait_service.CanceledWait] = []

        async def server() -> None:
            await lane.submit(claimed, token)
            submitted.set()

        async def cancel() -> None:
            await lane.entered.wait()
            canceled.append(await lane.cancel())

        with anyio.fail_after(15):
            async with anyio.create_task_group() as task_group:
                task_group.start_soon(server)
                task_group.start_soon(cancel)
                task_group.start_soon(lane.watch, cancel_blocked, submitted)

        assert cancel_blocked.is_set() and lane.bound_reached == [False]
        assert canceled == [wait_service.CanceledWait("checkpoint", ended=False, executable=True)]
        [resumed] = await lane.resume_runs()
        done = await lane.wait()
        assert (done.status, done.continuation, done.continuation_run_id) == (
            "released",
            "resumed",
            resumed.id,
        )
        assert (resumed.metadata_json or {})["resume_decisions"][0]["decision"] == "retry"
        assert await lane.receipts() == [_server_run_id(lane.wait_id)]
    finally:
        await lane.engine.dispose()
