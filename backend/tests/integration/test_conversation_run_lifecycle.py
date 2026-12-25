from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from fastapi import HTTPException
from sqlalchemy import select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.model import Model
from app.models.user import User
from app.services import conversation_run_service, trace_storage
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)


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
        deadline = loop.time() + 30.0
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
    from app.feature_settings import CHAT_STEER
    from app.services import conversation_run_recovery
    from app.services.conversation_run_fence import RunFence, RunOwnershipLost, lock_run_fence
    from tests.feature_setting_helpers import set_company_default
    from tests.integration._chat_recovery import save_model_boundary, stale_chat

    launched: list[RunFence] = []

    async def record_handoff(
        *, recovery_fence: RunFence, input_payload: Any, **kwargs: Any
    ) -> None:
        assert input_payload is None
        has_steer_store = kwargs["cfg"].steer_store is not None
        assert has_steer_store is inbox_at_admission
        assert kwargs["cfg"].checkpoint_id is not None
        assert kwargs["registry"].worker_instance_id == recovery_fence.worker_instance_id
        launched.append(recovery_fence)

    monkeypatch.setattr(conversation_run_recovery, "start_conversation_run", record_handoff)
    set_company_default(monkeypatch, CHAT_STEER, False)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", inbox_at_admission)
    async with stale_chat(monkeypatch) as dead:
        await save_model_boundary(dead.fence)
        monkeypatch.setattr(settings, "inbox_agent_sources_enabled", not inbox_at_admission)
        if not inbox_at_admission:
            set_company_default(monkeypatch, CHAT_STEER, True)
        if scheduler_jobs:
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
        ("approved", "recovery_checkpoint_unavailable"),
        ("approved_write", "recovery_effect_unconfirmed"),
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
            if fault in {"approved", "approved_write"}:
                run.source = "resume"
                run.recovery_runtime_digest = None
                run.metadata_json = {
                    key: value
                    for key, value in (run.metadata_json or {}).items()
                    if key != "recovery_preparation_digest"
                }
            if fault in {"uncertain_write", "completed_write", "approved_write"}:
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
                        status="started" if fault == "uncertain_write" else "completed",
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


@pytest.mark.asyncio
async def test_recovery_launches_a_run_whose_write_the_provider_refused_for_authentication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tool connection card 3-A16: the write was recorded ``auth_rejected`` (it had no
    effect, and the next generation replays its stored result), so recovery does not stop
    the run the way an unconfirmed or completed write does."""
    from app.models.conversation_run import ConversationRunToolReceipt
    from app.services import conversation_run_recovery
    from app.services.conversation_run_fence import RunFence, lock_run_fence
    from tests.integration._chat_recovery import save_model_boundary, stale_chat

    launched: list[RunFence] = []

    async def record_handoff(*, recovery_fence: RunFence, **_kwargs: Any) -> None:
        launched.append(recovery_fence)

    monkeypatch.setattr(conversation_run_recovery, "start_conversation_run", record_handoff)
    refused = {
        "id": None,
        "name": "send_mail",
        "content": "[MCP Auth Error] Gmail: sign-in expired",
        "tool_call_id": "refused-mail",
        "status": "error",
        "artifact": {
            "mcp_auth_error": {
                "call_unsent": True,
                "interrupt": {"type": "auth_required"},
            }
        },
    }
    async with stale_chat(monkeypatch) as dead:
        await save_model_boundary(dead.fence)
        async with dead.sessions() as db:
            run = await db.get(ConversationRun, dead.fence.run_id, with_for_update=True)
            assert run is not None
            db.add(
                ConversationRunToolReceipt(
                    run_id=run.id,
                    tenant_id=run.tenant_id,
                    org_id=run.org_id,
                    tool_call_id="refused-mail",
                    tool_name="send_mail",
                    arguments_sha256="5" * 64,
                    effect_kind="external_write",
                    owner_generation=run.owner_generation,
                    status="auth_rejected",
                    result_json=refused,
                )
            )
            await db.commit()

        assert await dead.sweep("next") == 1
        [replacement] = launched
        assert replacement.generation == dead.fence.generation + 1
        async with dead.sessions() as db:
            row = await lock_run_fence(db, replacement)
            assert (row.status, row.error_code, row.is_active) == ("running", None, True)
            receipt = await db.get(ConversationRunToolReceipt, (row.id, "refused-mail"))
            assert receipt is not None
            assert (receipt.status, receipt.result_json) == ("auth_rejected", refused)
