"""Tool connection waits created on real PostgreSQL (2-A1, 2-A9, 2-A20h, 2-A30).

A browser send over the real AG-UI route whose agent's required tool the caller has not
connected is saved pending with its ``input`` wait in one transaction, and nothing runs
or is counted until the connection (2-A1); a connection saved while the send is still
open is found by the first check (2-A30). A queued chat that fails at its launch for the
same reason gets its ``retry`` wait in the failing transaction, which holds the inputs
behind it, also against a queue claim racing that transaction; once connected the server
retries it once at its own place (2-A9). A launched run the executor fails for it opens
the wait in its failing transition, which locks the conversation before the run as the
run cancel does, so a cancel racing it waits for it (2-3, 2-5). The user's retry and the
server's retry of one failed input, under the conversation execution lock both take
first, run the input once whichever commits first (2-A20h).

The route, the queue, the launch's tool resolution, the run's failing transition, the run
cancel, the check job and the server submission are real. The queue wake-ups after a
release claim the next input without starting its run, and the model is never reached:
each launch here fails at its tool resolution, and the stubbed executor records any call.
"""

from __future__ import annotations

import uuid
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any
from uuid import UUID

import anyio
import pytest
from fastapi import Request
from httpx import ASGITransport, AsyncClient, Response
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_tool_connection_waits as job
from app.agent_runtime.run_metrics import RunMetricsAccumulator
from app.auth.cookies import ACTIVE_ORG_COOKIE
from app.authz.worker_conversation_scope import WorkerConversationTarget
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import tenant_encryption
from app.dependencies import CurrentUser, get_db
from app.main import create_app
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.credential import Credential
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.token_usage import TokenUsage
from app.models.tool import AgentToolLink, Tool
from app.models.tool_connection_wait import ToolConnectionWait
from app.routers.conversation_run_cancel import cancel_owned_conversation_run
from app.services import (
    ag_ui_retry,
    ag_ui_server_submission,
    ag_ui_start,
    ag_ui_submission,
    conversation_run_queue_service,
    conversation_run_service,
    conversation_run_worker,
    conversation_stream_service,
)
from app.services import conversation_run_queue_worker as queue_worker
from app.services import conversation_run_transitions as transitions
from app.services import tool_connection_wait_cleanup as cleanup
from app.services import tool_connection_wait_open as wait_open
from app.services import tool_connection_wait_worker as worker
from app.services.conversation_run_fence import claim_run_owner, run_fence_scope
from app.services.tool_connection_waits import request_checks_after_change
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.integration.test_conversation_queue_concurrency import (
    _enqueue,
    _postgres_session_factory,
    _seed_conversation,
)
from tests.login_fixture import fixture_access, fixture_csrf

pytestmark = pytest.mark.integration

_HOLD_SECONDS = 0.6
_HOLD_LIMIT_SECONDS = 10
RECEIPT = "application/vnd.moldy.run-receipt+json"


class _Lane:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.sessions, self.engine = _postgres_session_factory()
        self.claims: list[uuid.UUID] = []
        self.claimed_by: list[str] = []
        self.runs: dict[uuid.UUID, uuid.UUID] = {}
        self.executed: list[Any] = []
        self.entered = anyio.Event()
        for name, value in (
            ("tool_connection_card_enabled", True),
            ("tool_connection_wait_enabled", True),
            ("chat_run_execution", "api"),
            ("prepared_run_lease_enabled", False),
        ):
            monkeypatch.setattr(settings, name, value)
        for module in (
            worker,
            job,
            cleanup,
            queue_worker,
            conversation_run_worker,
            conversation_stream_service,
        ):
            monkeypatch.setattr(module, "async_session", self.sessions)
        monkeypatch.setattr(job, "_last_tenant", None)
        monkeypatch.setattr(job, "scheduler_leader_is_healthy", self._healthy)
        monkeypatch.setattr(worker, "dispatch_next_for_conversation", self.waker("job"))
        monkeypatch.setattr(
            ag_ui_server_submission, "dispatch_next_for_conversation", self.waker("server")
        )
        monkeypatch.setattr(queue_worker, "execute_agent_stream_langgraph", self._executor)
        monkeypatch.setattr(queue_worker, "execute_agent_stream", self._executor)
        monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", InMemorySaver)

    async def _healthy(self) -> bool:
        return True

    async def _executor(self, cfg: Any, payload: Any, **_: Any) -> AsyncGenerator[str, None]:
        self.executed.append(cfg)
        if False:
            yield ""

    def waker(self, source: str) -> Callable[[uuid.UUID], Awaitable[None]]:
        """A queue wake-up of ``source`` that claims without starting the run."""

        async def wake(conversation_id: uuid.UUID) -> None:
            await self.claim(conversation_id, source)

        return wake

    async def claim(self, conversation_id: uuid.UUID, source: str = "test") -> None:
        """The queue wake-up up to its claim; the run itself is not started."""
        if conversation_id != self.conversation_id:
            return
        async with self.sessions() as db:
            claimed = await conversation_run_queue_service.claim_next_input(
                db, conversation_id=conversation_id, context=self.context
            )
            await db.commit()
        if claimed is not None:
            self.claims.append(claimed.input.id)
            self.claimed_by.append(source)
            self.runs[claimed.input.id] = claimed.run.id

    async def finish(self, input_id: uuid.UUID) -> None:
        async with self.sessions() as db:
            run = await db.get_one(ConversationRun, self.runs[input_id])
            await conversation_run_service.transition_run(
                db, run, "running", worker_instance_id="pg-lane"
            )
            await conversation_run_service.transition_run(db, run, "completed")
            await db.commit()

    def pause(self, module: Any, *names: str, until: anyio.Event | None = None) -> list[bool]:
        """The first of ``module``'s ``names`` to return holds its caller's transaction
        for a while, or until ``until`` is set; the list returned gets whether ``until``
        was set within ``_HOLD_LIMIT_SECONDS``."""
        calls = {"left": 1}
        held: list[bool] = []
        for name in names:
            real = getattr(module, name)

            async def pausing(*args: Any, _real: Any = real, **kwargs: Any) -> Any:
                result = await _real(*args, **kwargs)
                if calls["left"] > 0:
                    calls["left"] -= 1
                    self.entered.set()
                    if until is None:
                        await anyio.sleep(_HOLD_SECONDS)
                    else:
                        with anyio.move_on_after(_HOLD_LIMIT_SECONDS) as limit:
                            await until.wait()
                        held.append(not limit.cancelled_caught)
                return result

            self.monkeypatch.setattr(module, name, pausing)
        return held

    async def seed(self) -> None:
        """A conversation whose agent has a required per-user tool the caller never
        connected."""
        self.user_id, self.agent_id, self.conversation_id = await _seed_conversation(self.sessions)
        self.context = unit_context(self.user_id)
        async with self.sessions() as db:
            tool = Tool(
                user_id=self.user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                definition_key="http_request",
                name="crm_lookup",
                parameters={},
                credential_mode="per_user",
                credential_definition_key="http_bearer",
            )
            db.add(tool)
            await db.flush()
            db.add(AgentToolLink(agent_id=self.agent_id, tool_id=tool.id, required=True))
            await db.commit()
            self.tool_id = tool.id

    async def connect(self) -> None:
        """The caller connects the tool in another tab: a key, its binding, then the
        binding save's check request (D6)."""
        async with self.sessions() as db:
            credential = Credential(
                user_id=self.user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                scope="personal",
                definition_key="http_bearer",
                name="CRM key",
                data_encrypted="x",
                key_id="k1",
                status="active",
            )
            db.add(credential)
            await db.flush()
            await tenant_encryption.seal(credential, {"token": "crm-secret"}, db=db)
            db.add(
                ResourceCredentialBinding(
                    org_id=TEST_ORG_ID,
                    tenant_id=TEST_TENANT_ID,
                    user_id=self.user_id,
                    resource_type="tool",
                    resource_id=self.tool_id,
                    credential_id=credential.id,
                )
            )
            await db.commit()
            credential_id = credential.id
        async with self.sessions() as db:
            await request_checks_after_change(
                db,
                tenant_id=TEST_TENANT_ID,
                credential_id=credential_id,
                user_id=self.user_id,
                org_id=TEST_ORG_ID,
            )

    @asynccontextmanager
    async def client(self) -> AsyncIterator[AsyncClient]:
        app = create_app()

        async def isolated_db() -> AsyncIterator[AsyncSession]:
            async with self.sessions() as db:
                yield db

        app.dependency_overrides[get_db] = isolated_db
        csrf = fixture_csrf(self.user_id)
        async with AsyncClient(
            transport=ASGITransport(app=app),
            base_url="http://test",
            headers={"X-CSRF-Token": csrf},
            cookies={
                settings.cookie_name_access: await fixture_access(
                    self.user_id, sessions=self.sessions
                ),
                settings.cookie_name_csrf: csrf,
                ACTIVE_ORG_COOKIE: str(TEST_ORG_ID),
            },
        ) as client:
            yield client

    async def post(self, client: AsyncClient, run_id: str, moldy: dict[str, Any]) -> Response:
        messages = [] if moldy else [{"id": "user1", "role": "user", "content": "find it"}]
        return await client.post(
            f"/api/conversations/{self.conversation_id}/ag-ui/runs",
            json={
                "threadId": str(self.conversation_id),
                "runId": run_id,
                "protocolVersion": "1.0",
                "messages": messages,
                **({"forwardedProps": {"moldy": moldy}} if moldy else {}),
            },
            headers={"Accept": RECEIPT, "X-Moldy-Connection-Wait": "1"},
        )

    async def waits(self) -> list[ToolConnectionWait]:
        async with self.sessions() as db:
            return list(
                await db.scalars(
                    select(ToolConnectionWait)
                    .where(ToolConnectionWait.conversation_id == self.conversation_id)
                    .order_by(ToolConnectionWait.created_at)
                )
            )

    async def inputs(self) -> list[ConversationRunInput]:
        async with self.sessions() as db:
            return list(
                await db.scalars(
                    select(ConversationRunInput)
                    .where(ConversationRunInput.conversation_id == self.conversation_id)
                    .order_by(ConversationRunInput.created_at)
                )
            )

    async def count(self, model: Any) -> int:
        async with self.sessions() as db:
            return int(
                await db.scalar(
                    select(func.count())
                    .select_from(model)
                    .where(model.conversation_id == self.conversation_id)
                )
                or 0
            )

    async def failed_launch(self) -> tuple[ConversationRunInput, ConversationRun]:
        """The real queue dispatch claims the next input and launches it here; its tool
        resolution fails for the missing connection."""
        claimed = await queue_worker.dispatch_next_for_conversation(self.conversation_id)
        assert claimed is not None and claimed.run_id is not None
        async with self.sessions() as db:
            failed = await db.get_one(ConversationRunInput, claimed.id)
            run = await db.get_one(ConversationRun, claimed.run_id)
        return failed, run


@pytest.fixture
async def lane(monkeypatch: pytest.MonkeyPatch) -> AsyncIterator[_Lane]:
    lane = _Lane(monkeypatch)
    try:
        await lane.seed()
        yield lane
    finally:
        await lane.engine.dispose()


@pytest.mark.asyncio
async def test_a_send_over_the_route_waits_and_runs_once_after_the_connection(
    lane: _Lane,
) -> None:
    """2-A1 (server side): the question and its wait are saved together; the route's own
    queue wake-up and the first check run nothing; after the connection the released
    input is claimed once, and a later check claims nothing more."""
    async with lane.client() as client:
        response = await lane.post(client, "sdkwaitpgsend", {})

    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith(RECEIPT)
    body = response.json()
    input_id, wait_id = UUID(body["inputId"]), UUID(body["connectionWait"]["waitId"])
    [wait] = await lane.waits()
    assert (wait.id, wait.target_kind, wait.status, wait.input_id) == (
        wait_id,
        "input",
        "verifying",
        input_id,
    )
    [queued] = await lane.inputs()
    assert (queued.id, queued.status) == (input_id, "pending")
    assert response.headers["x-moldy-input-id"] == str(input_id)

    await job.check_due_tool_connection_waits()

    [checked] = await lane.waits()
    assert checked.status == "waiting"
    assert (await lane.count(ConversationRun), await lane.count(TokenUsage)) == (0, 0)
    assert (lane.claims, lane.executed) == ([], [])

    await lane.connect()
    await job.check_due_tool_connection_waits()
    await job.check_due_tool_connection_waits()

    [done] = await lane.waits()
    assert (done.status, done.continuation) == ("released", "dispatched")
    assert lane.claims == [input_id]
    assert done.continuation_run_id == lane.runs[input_id]
    assert await lane.count(ConversationRun) == 1
    assert (await lane.count(TokenUsage), lane.executed) == (0, [])


@pytest.mark.asyncio
async def test_a_connection_saved_during_the_send_releases_at_the_first_check(
    lane: _Lane,
) -> None:
    """2-A30: the binding is saved and its check request finds no wait while the send's
    transaction is still open; the wait it then commits is due for a check at once, and
    the first check releases it."""
    connected = anyio.Event()
    connected_during_send = lane.pause(ag_ui_start, "open_input_wait", until=connected)
    with anyio.fail_after(30):
        async with lane.client() as client, anyio.create_task_group() as group:
            answers: list[Response] = []

            async def send() -> None:
                answers.append(await lane.post(client, "sdkwaitpgrace", {}))

            group.start_soon(send)
            await lane.entered.wait()
            await lane.connect()
            connected.set()

    assert connected_during_send == [True], "lane.connect() waited for the send's commit"
    [response] = answers
    assert response.status_code == 200, response.text
    input_id = UUID(response.json()["inputId"])
    [wait] = await lane.waits()
    assert wait.status == "verifying"
    assert wait.check_seq == 0

    await job.check_due_tool_connection_waits()

    [done] = await lane.waits()
    assert (done.status, done.continuation) == ("released", "dispatched")
    assert lane.claims == [input_id]


@pytest.mark.asyncio
async def test_a_queued_chat_failing_at_its_launch_is_retried_once_in_its_place(
    lane: _Lane,
) -> None:
    """2-A9: the failing transaction opens the retry wait, which holds the two inputs
    behind it; once connected the server's retry takes the failed input's priority and
    position and runs once, then the two run in order."""
    ids = [
        await _enqueue(
            lane.sessions,
            user_id=lane.user_id,
            conversation_id=lane.conversation_id,
            request_id=name,
        )
        for name in ("first", "second", "third")
    ]

    failed, run = await lane.failed_launch()

    assert (failed.id, failed.status) == (ids[0], "failed")
    assert (run.status, run.error_code) == ("failed", "credential_binding_required")
    assert requirements.resources_of((run.metadata_json or {})[requirements.CONNECTION_KEY]) == {
        ("tool", str(lane.tool_id))
    }
    [wait] = await lane.waits()
    assert (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) == (
        "retry",
        "verifying",
        failed.id,
        run.id,
    )
    assert await queue_worker.dispatch_next_for_conversation(lane.conversation_id) is None
    assert [row.status for row in await lane.inputs()] == ["failed", "pending", "pending"]

    await lane.connect()
    await job.check_due_tool_connection_waits()

    [done] = await lane.waits()
    assert (done.status, done.continuation) == ("released", "retry_submitted")
    retry_id = done.continuation_input_id
    assert retry_id is not None and lane.claims == [retry_id]
    async with lane.sessions() as db:
        retry = await db.get_one(ConversationRunInput, retry_id)
    assert retry.client_request_id == f"agui-retry:{failed.id.hex}"
    assert (retry.priority, retry.position) == (failed.priority, failed.position)
    for _ in range(3):
        await lane.finish(lane.claims[-1])
        await lane.claim(lane.conversation_id)
    assert lane.claims == [retry_id, ids[1], ids[2]]
    assert len(await lane.inputs()) == 4
    assert lane.executed == []


@pytest.mark.asyncio
async def test_a_claim_racing_the_failing_launch_finds_the_retry_wait(
    lane: _Lane, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-3, 2-A9: the retry wait is made in the transaction that fails the launch, under
    its conversation lock. A queue claim that starts while that transaction is still open
    waits for its commit and then finds the failed run with its wait, so the input behind
    stays pending instead of running first."""
    ids = [
        await _enqueue(
            lane.sessions,
            user_id=lane.user_id,
            conversation_id=lane.conversation_id,
            request_id=name,
        )
        for name in ("first", "second")
    ]
    real = wait_open.open_retry_wait

    with anyio.fail_after(30):
        async with anyio.create_task_group() as group:

            async def racing(db: AsyncSession, **kwargs: Any) -> Any:
                group.start_soon(lane.claim, lane.conversation_id, "race")
                await anyio.sleep(_HOLD_SECONDS)
                return await real(db, **kwargs)

            monkeypatch.setattr(wait_open, "open_retry_wait", racing)
            failed, run = await lane.failed_launch()

    assert (failed.id, failed.status, run.status) == (ids[0], "failed", "failed")
    [wait] = await lane.waits()
    assert (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) == (
        "retry",
        "verifying",
        ids[0],
        run.id,
    )
    assert lane.claims == []
    assert [row.status for row in await lane.inputs()] == ["failed", "pending"]


@pytest.mark.asyncio
async def test_a_run_cancel_racing_the_executor_failure_waits_for_its_retry_wait(
    lane: _Lane,
) -> None:
    """2-3, 2-5 lock order: the run executor fails its launched run for the missing
    connection, and the failing transition, under the executor's run ownership, opens the
    retry wait. It locks the conversation before the run, as the run cancel does: held
    right after its first lock while the cancel starts, it commits first, and the cancel
    that waited for it finds the run failed with its wait; nothing deadlocks. The
    transition gets the failure the executor records."""
    ids = [
        await _enqueue(
            lane.sessions,
            user_id=lane.user_id,
            conversation_id=lane.conversation_id,
            request_id=name,
        )
        for name in ("first", "second")
    ]
    await lane.claim(lane.conversation_id)
    run_id = lane.runs[ids[0]]
    async with lane.sessions() as db:
        run = await db.get_one(ConversationRun, run_id)
        await conversation_run_service.transition_run(
            db, run, "running", worker_instance_id="pg-lane"
        )
        fence = claim_run_owner(run, "pg-lane")
        await db.commit()
    missing = requirements.requirement(
        reason="missing",
        resource_type="tool",
        resource_id=lane.tool_id,
        resource_name="crm_lookup",
        subject_user_id=lane.user_id,
        requester_user_id=lane.user_id,
        connect_kind="binding",
        tool_names=["crm_lookup"],
        definition_key="http_bearer",
    )
    lane.pause(transitions, "load_worker_conversation", "lock_run_fence")
    failed: list[tuple[str, str | None]] = []
    canceled: list[str] = []

    async def fail() -> None:
        with run_fence_scope(fence):
            run, status = await conversation_run_worker._transition(
                run_id,
                "failed",
                error_code="credential_binding_required",
                error_message="Connect the tool first.",
                connection=[missing],
                cancellation_ack_worker_id="pg-lane",
                run_metrics=RunMetricsAccumulator(started_at=None),
                model_name="pg-lane",
                tenant=lane.context,
                retry_target=WorkerConversationTarget(lane.conversation_id, lane.context),
            )
        assert run is not None
        failed.append((status, run.error_code))

    async def cancel() -> None:
        await lane.entered.wait()
        async with lane.sessions() as db:
            result = await cancel_owned_conversation_run(
                db=db,
                conversation_id=lane.conversation_id,
                run_id=run_id,
                user=CurrentUser(id=lane.user_id, email="owner@example.test", name="Owner"),
                context=lane.context,
                request=Request({"type": "http", "headers": []}),
            )
            canceled.append(result.run.status)

    with anyio.fail_after(30):
        async with anyio.create_task_group() as group:
            group.start_soon(fail)
            group.start_soon(cancel)

    assert failed == [("failed", "credential_binding_required")]
    assert canceled == ["failed"]
    [wait] = await lane.waits()
    assert (wait.target_kind, wait.status, wait.input_id, wait.source_run_id) == (
        "retry",
        "verifying",
        ids[0],
        run_id,
    )
    await lane.claim(lane.conversation_id)
    assert lane.claims == [ids[0]]
    assert [row.status for row in await lane.inputs()] == ["claimed", "pending"]


@pytest.mark.asyncio
@pytest.mark.parametrize("first", ["user", "server"])
async def test_the_user_retry_and_the_server_retry_run_the_input_once(
    lane: _Lane, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    """2-A20h: the check job holds the retry wait ``continuing`` when the user presses
    "다시 시도". Whichever acceptance takes the conversation lock first commits; the other
    is refused (the user's retry ends the wait ``superseded``, the server's releases it),
    so the failed input is retried once and nothing deadlocks. When the user's retry
    commits first, the server finishes its refusal only after the user's route has woken
    the queue: the retry is claimed by that wake-up, so it was not held behind its own wait
    (a retry left behind a continuing wait is claimed by the job's wake-up instead)."""
    failed_id = await _enqueue(
        lane.sessions,
        user_id=lane.user_id,
        conversation_id=lane.conversation_id,
        request_id="failed",
    )
    _, run = await lane.failed_launch()
    [wait] = await lane.waits()
    routed = anyio.Event()
    route_wake = lane.waker("route")

    async def route(conversation_id: uuid.UUID) -> None:
        try:
            await route_wake(conversation_id)
        finally:
            routed.set()

    monkeypatch.setattr(queue_worker, "dispatch_next_for_conversation", route)
    await lane.connect()
    token = uuid.uuid4()
    async with lane.sessions() as db:
        row = await db.get_one(ToolConnectionWait, wait.id)
        row.status, row.lease_token = "continuing", token
        row.lease_until = utc_now_naive() + timedelta(seconds=60)
        await db.commit()
    claimed = worker.ClaimedWait(
        id=wait.id,
        token=token,
        seq=0,
        status="continuing",
        target_kind="retry",
        tenant_id=TEST_TENANT_ID,
        conversation_id=lane.conversation_id,
        user_id=lane.user_id,
        input_id=failed_id,
        source_run_id=run.id,
        requirements=(),
    )
    answers: list[Response] = []

    async def server() -> None:
        async with lane.sessions() as db:
            await worker.submit_continuation(db, lane.context, claimed, token)

    async def user(client: AsyncClient) -> None:
        moldy = {"operation": "retry", "retryInputId": str(failed_id)}
        answers.append(await lane.post(client, "sdkretrypgrace", moldy))

    if first == "server":
        lane.pause(ag_ui_submission, "accept_start")
    else:
        lane.pause(ag_ui_retry, "load_retry_start")
        end = worker._end_continuing

        async def after_the_route(*args: Any, **kwargs: Any) -> None:
            with anyio.fail_after(10):
                await routed.wait()
            await end(*args, **kwargs)

        monkeypatch.setattr(worker, "_end_continuing", after_the_route)
    with anyio.fail_after(30):
        async with lane.client() as client, anyio.create_task_group() as group:
            if first == "server":
                group.start_soon(server)
                await lane.entered.wait()
                group.start_soon(user, client)
            else:
                group.start_soon(user, client)
                await lane.entered.wait()
                group.start_soon(server)

    [answer] = answers
    retries = [
        row.id
        for row in await lane.inputs()
        if row.client_request_id == f"agui-retry:{failed_id.hex}"
    ]
    assert len(retries) == 1 and lane.claims == retries
    [done] = await lane.waits()
    if first == "server":
        assert answer.status_code in {404, 409}, answer.text
        assert (done.status, done.continuation, done.continuation_input_id) == (
            "released",
            "retry_submitted",
            retries[0],
        )
        assert lane.claimed_by == ["server"]
    else:
        assert answer.status_code == 200, answer.text
        assert answer.json() == {"inputId": str(retries[0])}
        assert (done.status, done.continuation, done.continuation_input_id) == (
            "superseded",
            "retry_submitted",
            None,
        )
        assert lane.claimed_by == ["route"]
    assert lane.executed == []
