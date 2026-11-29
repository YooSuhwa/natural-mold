from __future__ import annotations

import asyncio
import contextlib
import os
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any
from unittest.mock import patch

import pytest
from fastapi import HTTPException
from httpx import AsyncClient
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent_runtime import event_names
from app.agent_runtime.streaming import format_sse
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.message_event import MessageEvent
from app.models.model import Model
from app.models.user import User
from app.services import conversation_run_service, trace_storage
from app.services.conversation_run_worker import RunTaskRegistry, reset_run_task_registry_for_tests
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.integration.run_status_wait import wait_for_run_status as _wait_for_run_status


@pytest.fixture
def patch_runtime_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.services.conversation_stream_service.async_session", TestSession)
    monkeypatch.setattr("app.services.conversation_run_worker.async_session", TestSession)


def _events(run_id: str, *, content: str = "ok") -> list[dict[str, Any]]:
    return [
        {
            "id": f"{run_id}-1",
            "event": event_names.MESSAGE_START,
            "data": {"id": run_id, "role": "assistant"},
        },
        {
            "id": f"{run_id}-2",
            "event": event_names.CONTENT_DELTA,
            "data": {"delta": content},
        },
        {
            "id": f"{run_id}-3",
            "event": event_names.MESSAGE_END,
            "data": {"content": content, "usage": {}, "status": "completed"},
        },
    ]


async def _publish_event(kwargs: dict[str, Any], evt: dict[str, Any]) -> str:
    kwargs["broker"].publish_nowait(evt)
    kwargs["trace_sink"].append(evt)
    await kwargs["persist_callback"]([evt])
    return format_sse(evt["event"], evt["data"], event_id=evt["id"])


async def _audit_actions_for_run(run_id: str) -> set[str]:
    async with TestSession() as db:
        rows = (
            (await db.execute(select(AuditEvent).where(AuditEvent.run_id == run_id)))
            .scalars()
            .all()
        )
    return {row.action for row in rows}


@pytest.mark.asyncio
async def test_first_accepted_run_wins_runtime_policy_snapshot_under_postgres_lock() -> None:
    raw_url = os.environ.get("INTEGRATION_DATABASE_URL")
    if not raw_url:
        pytest.skip("INTEGRATION_DATABASE_URL is required for the PostgreSQL lock test")
    parsed_url = make_url(raw_url)
    if not (parsed_url.database or "").startswith("moldy_pg_lane_"):
        pytest.fail("runtime-policy concurrency test requires a disposable lane database")
    engine = create_async_engine(parsed_url.set(drivername="postgresql+asyncpg"))
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    user_id = uuid.uuid4()
    model_id = uuid.uuid4()
    agent_id = uuid.uuid4()
    conversation_id = uuid.uuid4()
    async with session_factory() as db:
        db.add(
            User(
                id=user_id,
                email=f"policy-race-{user_id.hex}@test.local",
                name="Policy Race",
                hashed_password="h",
            )
        )
        db.add(
            Model(
                id=model_id,
                provider="openai",
                model_name=f"policy-race-{model_id.hex}",
                display_name="Policy Race Model",
            )
        )
        await db.flush()
        await ensure_unit_scope(
            db, CurrentUser(id=user_id, email=f"{user_id}@fixture.local", name="Race fixture")
        )
        db.add(
            Agent(
                id=agent_id,
                user_id=user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                name="Policy Race Agent",
                system_prompt="Stay deterministic.",
                model_id=model_id,
                runtime_policy={"version": 1, "todo": {"enabled": False}},
            )
        )
        db.add(
            Conversation(
                id=conversation_id,
                agent_id=agent_id,
                user_id=user_id,
                org_id=TEST_ORG_ID,
                tenant_id=TEST_TENANT_ID,
                agent_name_snapshot="Race fixture",
                title="Policy Race",
                last_activity_at=datetime.now(UTC),
            )
        )
        await db.commit()

    winner_ready = asyncio.Event()
    release_winner = asyncio.Event()
    contender_pid_ready = asyncio.Event()
    contender_pid: int | None = None

    async def create_winner() -> tuple[uuid.UUID, str | None]:
        async with session_factory() as db, db.begin():
            run = await conversation_run_service.create_run(
                db,
                conversation_id=conversation_id,
                agent_id=agent_id,
                context=unit_context(user_id),
                source="chat",
                input_preview="winner",
            )
            locked_agent = await db.get(Agent, agent_id)
            assert locked_agent is not None
            locked_agent.runtime_policy = {"version": 1, "todo": {"enabled": True}}
            winner_ready.set()
            await release_winner.wait()
            return run.id, run.runtime_policy_hash

    async def create_contender() -> tuple[int, str]:
        nonlocal contender_pid
        await winner_ready.wait()
        async with session_factory() as db, db.begin():
            contender_pid = await db.scalar(text("SELECT pg_backend_pid()"))
            assert contender_pid is not None
            contender_pid_ready.set()
            try:
                await conversation_run_service.create_run(
                    db,
                    conversation_id=conversation_id,
                    agent_id=agent_id,
                    context=unit_context(user_id),
                    source="chat",
                    input_preview="contender",
                )
            except HTTPException as exc:
                return exc.status_code, str(exc.detail)
        raise AssertionError("the contender must not create a second active run")

    async def wait_until_contender_waits_on_lock(pid: int) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5.0
        while loop.time() < deadline:
            async with session_factory() as observer:
                wait_event_type = await observer.scalar(
                    text("SELECT wait_event_type FROM pg_stat_activity WHERE pid = :pid"),
                    {"pid": pid},
                )
            if wait_event_type == "Lock":
                return
            await asyncio.sleep(0.01)
        raise AssertionError("contender did not reach the PostgreSQL row lock")

    try:
        winner_task = asyncio.create_task(create_winner())
        await winner_ready.wait()
        contender_task = asyncio.create_task(create_contender())
        await contender_pid_ready.wait()
        assert contender_pid is not None
        await wait_until_contender_waits_on_lock(contender_pid)
        assert not contender_task.done()
        release_winner.set()
        (winner_run_id, winner_hash), contender_error = await asyncio.gather(
            winner_task,
            contender_task,
        )

        async with session_factory() as db:
            conversation = await db.get(Conversation, conversation_id)
            agent = await db.get(Agent, agent_id)
            runs = list(
                (
                    await db.scalars(
                        select(ConversationRun).where(
                            ConversationRun.conversation_id == conversation_id
                        )
                    )
                ).all()
            )
        assert conversation is not None
        assert agent is not None
        assert conversation.runtime_policy_snapshot is not None
        assert conversation.runtime_policy_snapshot["todo"] == {"enabled": False}
        assert conversation.runtime_policy_hash == winner_hash
        assert agent.runtime_policy == {"version": 1, "todo": {"enabled": True}}
        assert contender_error == (409, "Conversation already has an active run")
        assert [run.id for run in runs] == [winner_run_id]
        assert runs[0].runtime_policy_hash == conversation.runtime_policy_hash
    finally:
        release_winner.set()
        await engine.dispose()


@pytest.mark.asyncio
async def test_post_message_creates_durable_run_and_finalizes_completed(
    client: AsyncClient,
    patch_runtime_sessions: None,
) -> None:
    conversation_id = await seed_conversation_with_agent()

    async def mock_stream(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        for evt in _events(kwargs["run_id"]):
            yield await _publish_event(kwargs, evt)

    with patch("app.routers.conversation_messages.execute_agent_stream", side_effect=mock_stream):
        resp = await client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={"content": "hello durable run"},
        )

    assert resp.status_code == 200
    run_id = resp.headers["x-run-id"]
    assert uuid.UUID(run_id)
    assert f'"id":"{run_id}"' in resp.text

    run = await _wait_for_run_status(run_id, "completed")
    assert run.conversation_id == conversation_id
    assert run.source == "chat"
    assert run.is_active is False
    assert run.last_event_id == f"{run_id}-3"

    async with TestSession() as db:
        record = (
            await db.execute(select(MessageEvent).where(MessageEvent.assistant_msg_id == run_id))
        ).scalar_one()
        assert record.status == "completed"
    assert await _audit_actions_for_run(run_id) >= {
        "conversation.run_start",
        "conversation.run_complete",
    }


@pytest.mark.asyncio
async def test_worker_continues_after_initial_stream_disconnect(
    client: AsyncClient,
    patch_runtime_sessions: None,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    first_event_published = asyncio.Event()
    release_worker = asyncio.Event()
    captured: dict[str, str] = {}

    async def mock_stream(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        run_id = kwargs["run_id"]
        captured["run_id"] = run_id
        events = _events(run_id, content="detached")
        yield await _publish_event(kwargs, events[0])
        first_event_published.set()
        await release_worker.wait()
        for evt in events[1:]:
            yield await _publish_event(kwargs, evt)

    with patch("app.routers.conversation_messages.execute_agent_stream", side_effect=mock_stream):
        post_task = asyncio.create_task(
            client.post(
                f"/api/conversations/{conversation_id}/messages",
                json={"content": "disconnect after first event"},
            )
        )
        await first_event_published.wait()
        run_id = captured["run_id"]
        post_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await post_task
        release_worker.set()
        run = await _wait_for_run_status(run_id, "completed")

    assert run.is_active is False
    assert run.last_event_id == f"{run_id}-3"

    # Keep any failed worker task from leaking into later tests if the assertion
    # above times out while the mock is still paused.
    if not release_worker.is_set():
        release_worker.set()
    with contextlib.suppress(asyncio.CancelledError):
        await asyncio.sleep(0)


@pytest.mark.asyncio
async def test_worker_shutdown_marks_owned_active_run_stale(
    client: AsyncClient,
    patch_runtime_sessions: None,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    registry = RunTaskRegistry(worker_instance_id="shutdown-test-worker")
    reset_run_task_registry_for_tests(registry)
    started = asyncio.Event()
    captured: dict[str, str] = {}

    async def blocking_stream(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        captured["run_id"] = kwargs["run_id"]
        started.set()
        await asyncio.Event().wait()
        if False:  # pragma: no cover - keeps this an async generator
            yield ""

    try:
        with patch(
            "app.routers.conversation_messages.execute_agent_stream",
            side_effect=blocking_stream,
        ):
            post_task = asyncio.create_task(
                client.post(
                    f"/api/conversations/{conversation_id}/messages",
                    json={"content": "shutdown while running"},
                )
            )

            await started.wait()
            run_id = captured["run_id"]

            await registry.shutdown(timeout_seconds=0.5)
            resp = await post_task
            assert resp.status_code == 200

        run = await _wait_for_run_status(run_id, "stale")
        assert run.worker_instance_id == registry.worker_instance_id
        assert run.is_active is False
        assert run.error_code == "worker_shutdown"
        assert "conversation.run_stale" in await _audit_actions_for_run(run_id)
    finally:
        reset_run_task_registry_for_tests()


@pytest.mark.asyncio
async def test_cancel_endpoint_cancels_running_worker_and_closes_replay_log(
    client: AsyncClient,
    patch_runtime_sessions: None,
) -> None:
    conversation_id = await seed_conversation_with_agent()
    registry = RunTaskRegistry(worker_instance_id="cancel-test-worker")
    reset_run_task_registry_for_tests(registry)
    started = asyncio.Event()
    captured: dict[str, str] = {}

    async def blocking_stream(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        run_id = kwargs["run_id"]
        captured["run_id"] = run_id
        yield await _publish_event(
            kwargs,
            {
                "id": f"{run_id}-1",
                "event": event_names.MESSAGE_START,
                "data": {"id": run_id, "role": "assistant"},
            },
        )
        yield await _publish_event(
            kwargs,
            {
                "id": f"{run_id}-2",
                "event": event_names.CONTENT_DELTA,
                "data": {"delta": "partial before cancel"},
            },
        )
        started.set()
        await asyncio.Event().wait()
        if False:  # pragma: no cover - keeps this an async generator
            yield ""

    try:
        with patch(
            "app.routers.conversation_messages.execute_agent_stream",
            side_effect=blocking_stream,
        ):
            post_task = asyncio.create_task(
                client.post(
                    f"/api/conversations/{conversation_id}/messages",
                    json={"content": "cancel this run"},
                )
            )
            await started.wait()
            run_id = captured["run_id"]

            cancel_resp = await client.post(
                f"/api/conversations/{conversation_id}/runs/{run_id}/cancel"
            )
            assert cancel_resp.status_code == 200
            assert cancel_resp.json()["status"] == "canceling"

            post_resp = await post_task
            assert post_resp.status_code == 200

        run = await _wait_for_run_status(run_id, "canceled")
        assert run.is_active is False
        assert run.cancel_requested_at is not None

        async with TestSession() as db:
            record = (
                await db.execute(
                    select(MessageEvent).where(MessageEvent.assistant_msg_id == run_id)
                )
            ).scalar_one()
            assert record.status == "completed"
            events = await trace_storage.load_events(db, record)
            assert events[-1]["event"] == event_names.MESSAGE_END
            assert events[-1]["data"]["status"] == "canceled"
        assert await _audit_actions_for_run(run_id) >= {
            "conversation.run_start",
            "conversation.run_cancel_request",
            "conversation.run_canceled",
        }
    finally:
        await registry.shutdown(timeout_seconds=0.5)
        reset_run_task_registry_for_tests()


@pytest.mark.asyncio
async def test_interrupt_event_finalizes_run_as_interrupted(
    client: AsyncClient,
    patch_runtime_sessions: None,
) -> None:
    conversation_id = await seed_conversation_with_agent()

    async def interrupting_stream(*args: Any, **kwargs: Any) -> AsyncGenerator[str, None]:
        run_id = kwargs["run_id"]
        events = [
            {
                "id": f"{run_id}-1",
                "event": event_names.MESSAGE_START,
                "data": {"id": run_id, "role": "assistant"},
            },
            {
                "id": f"{run_id}-2",
                "event": event_names.INTERRUPT,
                "data": {
                    "interrupt_id": "approval:1",
                    "action_requests": [],
                    "review_configs": [],
                },
            },
            {
                "id": f"{run_id}-3",
                "event": event_names.MESSAGE_END,
                "data": {"content": "", "usage": {}, "status": "completed"},
            },
        ]
        for evt in events:
            yield await _publish_event(kwargs, evt)

    with patch(
        "app.routers.conversation_messages.execute_agent_stream",
        side_effect=interrupting_stream,
    ):
        resp = await client.post(
            f"/api/conversations/{conversation_id}/messages",
            json={"content": "needs approval"},
        )

    assert resp.status_code == 200
    run_id = resp.headers["x-run-id"]

    run = await _wait_for_run_status(run_id, "interrupted")
    assert run.is_active is False
    assert run.interrupt_id == "approval:1"

    async with TestSession() as db:
        record = (
            await db.execute(select(MessageEvent).where(MessageEvent.assistant_msg_id == run_id))
        ).scalar_one()
        assert record.status == "completed"
    assert "conversation.run_interrupted" in await _audit_actions_for_run(run_id)


@pytest.mark.parametrize("inbox_at_admission", [False, True], ids=["inbox-off", "inbox-on"])
@pytest.mark.parametrize("scheduler_jobs", [False, True], ids=["owners", "leader-sweeps"])
@pytest.mark.asyncio
async def test_recovery_competing_workers_claim_once_and_reject_old_fence(
    monkeypatch: pytest.MonkeyPatch,
    scheduler_jobs: bool,
    inbox_at_admission: bool,
) -> None:
    from functools import partial

    from app.config import settings
    from app.database import platform_sessions, tenant_session
    from app.services import conversation_run_recovery
    from app.services.conversation_run_fence import RunFence, RunOwnershipLost, lock_run_fence
    from tests.feature_setting_helpers import company_default_on
    from tests.integration._chat_recovery import save_model_boundary, stale_chat

    launched: list[RunFence] = []

    async def record_handoff(
        *, recovery_fence: RunFence, input_payload: Any, **kwargs: Any
    ) -> None:
        # The actual worker is exercised elsewhere. Capture what the scheduler hands off
        # after its independent PG transaction, including its no-new-input guarantee.
        assert input_payload is None
        has_steer_store = kwargs["cfg"].steer_store is not None
        assert has_steer_store is inbox_at_admission
        assert kwargs["cfg"].checkpoint_id is not None
        assert kwargs["registry"].worker_instance_id == recovery_fence.worker_instance_id
        launched.append(recovery_fence)

    monkeypatch.setattr(conversation_run_recovery, "start_conversation_run", record_handoff)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", inbox_at_admission)
    async with stale_chat(monkeypatch) as dead:
        await save_model_boundary(dead.fence)
        # Change what a new run would get. Takeover must rebuild the original graph.
        monkeypatch.setattr(settings, "inbox_agent_sources_enabled", not inbox_at_admission)
        if not inbox_at_admission:
            company_default_on(monkeypatch)
        if scheduler_jobs:
            # Both registered jobs run with separate transactions against the same owner.
            monkeypatch.setattr(
                conversation_run_recovery,
                "recover_stale_chat_runs",
                partial(
                    conversation_run_recovery.recover_stale_chat_runs,
                    company_session=partial(tenant_session, maker=dead.sessions),
                ),
            )
            factory = platform_sessions("conversation_run.lifecycle", maker=dead.sessions)
            await asyncio.gather(
                conversation_run_recovery.sweep_recoverable_chat_runs(session_factory=factory),
                conversation_run_service.sweep_stale_conversation_runs(session_factory=factory),
            )
        else:
            results = await asyncio.gather(dead.sweep("next-a"), dead.sweep("next-b"))
            assert sorted(results) == [0, 1]
        assert len(launched) == 1
        replacement = launched[0]
        assert replacement.run_id == dead.fence.run_id
        assert replacement.generation == dead.fence.generation + 1
        assert replacement.owner_token != dead.fence.owner_token
        assert await dead.sweep("later") == 0
        async with dead.sessions() as db:
            with pytest.raises(RunOwnershipLost):
                await lock_run_fence(db, dead.fence)
            row = await lock_run_fence(db, replacement)
            assert row.is_active and row.recovery_attempts == 1
            audit = await db.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == str(row.id),
                    AuditEvent.action == "conversation.run_recovered",
                )
            )
            assert len(audit.all()) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("fault", "reason"),
    [
        ("uncertain_write", "recovery_effect_unconfirmed"),
        ("completed_write", "recovery_effect_unconfirmed"),
        ("checkpoint_loss", "recovery_checkpoint_unavailable"),
        ("partial_output", "recovery_output_started"),
        ("revoked_membership", "recovery_authority_revoked"),
        ("exhausted", "recovery_limit_reached"),
        ("changed_policy", "recovery_policy_changed"),
        ("disabled", "recovery_disabled"),
    ],
)
async def test_recovery_stops_under_lock_and_never_launches_again(
    monkeypatch: pytest.MonkeyPatch, fault: str, reason: str
) -> None:
    from app.config import settings
    from app.models.conversation_run import ConversationRunToolReceipt
    from app.models.organization import OrganizationMember
    from app.services import conversation_run_recovery
    from tests.integration._chat_recovery import save_model_boundary, stale_chat

    launches: list[uuid.UUID] = []

    async def unexpected_launch(*, run_id: uuid.UUID, **_kwargs: Any) -> None:
        launches.append(run_id)

    monkeypatch.setattr(conversation_run_recovery, "start_conversation_run", unexpected_launch)
    async with stale_chat(monkeypatch) as dead:
        if fault == "completed_write":
            await save_model_boundary(dead.fence, completed_write="sent-mail")
        elif fault in {"uncertain_write", "partial_output"}:
            await save_model_boundary(dead.fence)
        async with dead.sessions() as db:
            run = await db.get(ConversationRun, dead.fence.run_id, with_for_update=True)
            assert run is not None
            if fault in {"uncertain_write", "completed_write"}:
                db.add(
                    ConversationRunToolReceipt(
                        run_id=run.id,
                        tenant_id=run.tenant_id,
                        org_id=run.org_id,
                        tool_call_id="sent-mail",
                        tool_name="send_mail",
                        arguments_sha256="5" * 64,
                        effect_kind="external_write",
                        owner_generation=run.owner_generation,
                        status="completed" if fault == "completed_write" else "started",
                    )
                )
            elif fault == "partial_output":
                await trace_storage.append_events(
                    db,
                    conversation_id=run.conversation_id,
                    assistant_msg_id=str(run.id),
                    events_chunk=[
                        {
                            "id": f"{run.id}-1",
                            "seq": 1,
                            "run_id": str(run.id),
                            "thread_id": str(run.conversation_id),
                            "namespace": [],
                            "method": "messages",
                            "data": {
                                "event": "content-block-delta",
                                "content": {"type": "text", "text": "partial"},
                            },
                        }
                    ],
                )
            elif fault == "revoked_membership":
                membership = await db.get(OrganizationMember, (run.org_id, run.user_id))
                assert membership is not None
                await db.delete(membership)
            elif fault == "exhausted":
                run.recovery_attempts = settings.chat_run_recovery_max_attempts
            elif fault == "changed_policy":
                run.recovery_runtime_digest = "0" * 64
            elif fault == "disabled":
                monkeypatch.setattr(settings, "chat_run_recovery_enabled", False)
            await db.commit()

        assert await dead.sweep("next") == 0
        assert await dead.sweep("retry") == 0
        assert launches == []
        async with dead.sessions() as db:
            run = await db.get(ConversationRun, dead.fence.run_id)
            assert run is not None and not run.is_active
            assert (run.status, run.error_code) == ("failed", reason)
            conversation = await db.get(Conversation, run.conversation_id)
            assert conversation is not None and conversation.queue_paused
            audits = await db.scalars(
                select(AuditEvent).where(
                    AuditEvent.run_id == str(run.id),
                    AuditEvent.action == "conversation.run_recovery_blocked",
                )
            )
            assert len(audits.all()) == 1
