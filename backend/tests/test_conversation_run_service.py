from __future__ import annotations

import uuid
from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime
from datetime import timedelta

import pytest
from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_policy import resolve_runtime_policy, runtime_policy_to_json
from app.dependencies import CurrentUser
from app.exceptions import ConflictError
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_artifact import ConversationArtifact
from app.models.conversation_run import ConversationRun
from app.models.conversation_run import utc_now_naive as run_utc_now_naive
from app.models.message_event import MessageEvent
from app.models.model import Model
from app.models.user import User
from app.services import conversation_run_service
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID


async def _seed_agent_and_conversation(
    db: AsyncSession,
    *,
    user_id: uuid.UUID = TEST_USER_ID,
    conversation_title: str = "Run lifecycle",
) -> tuple[Agent, Conversation]:
    user = User(id=user_id, email=f"{user_id}@test.local", name="Run Owner")
    db.add(user)
    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()
    await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))
    agent = Agent(
        user_id=user.id,
        name="Run Agent",
        system_prompt="You are helpful.",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()
    conversation = Conversation(
        agent_id=agent.id,
        title=conversation_title,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    db.add(conversation)
    await db.flush()
    return agent, conversation


@pytest.mark.asyncio
async def test_first_run_snapshots_current_agent_policy_and_copies_provenance(
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    agent.runtime_policy = {"version": 1, "todo": {"enabled": False}}

    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="first",
    )

    resolved = resolve_runtime_policy(agent.runtime_policy)
    assert conversation.runtime_policy_snapshot == runtime_policy_to_json(resolved.effective)
    assert (
        conversation.runtime_policy_version,
        conversation.runtime_policy_hash,
        conversation.runtime_policy_source,
    ) == (1, resolved.policy_hash, "stored")
    assert (
        run.runtime_policy_version,
        run.runtime_policy_hash,
        run.runtime_policy_source,
    ) == (1, resolved.policy_hash, "stored")


@pytest.mark.asyncio
async def test_existing_conversation_snapshot_survives_agent_policy_edit(
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    first = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="first",
    )
    await conversation_run_service.transition_run(db, first, "failed")
    original_tuple = (
        conversation.runtime_policy_version,
        conversation.runtime_policy_hash,
        conversation.runtime_policy_source,
    )
    agent.runtime_policy = {"version": 1, "todo": {"enabled": False}}

    follow_up = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="follow-up",
    )

    assert (
        follow_up.runtime_policy_version,
        follow_up.runtime_policy_hash,
        follow_up.runtime_policy_source,
    ) == original_tuple


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("field_name", "corrupted_value"),
    [
        ("runtime_policy_version", 2),
        ("runtime_policy_hash", "0" * 64),
        ("runtime_policy_source", "stored"),
    ],
)
async def test_resume_rejects_parent_policy_tuple_mismatch_before_new_run(
    db: AsyncSession,
    field_name: str,
    corrupted_value: int | str,
) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    parent = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="approval",
    )
    await conversation_run_service.transition_run(db, parent, "running")
    await conversation_run_service.transition_run(db, parent, "interrupted", interrupt_id="i-1")
    setattr(parent, field_name, corrupted_value)

    with pytest.raises(ConflictError) as exc:
        await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=agent.id,
            context=unit_context(agent.user_id),
            source="resume",
            input_preview=None,
            parent_run_id=parent.id,
            interrupt_id="i-1",
        )

    assert exc.value.status == 409
    assert exc.value.code == "RUNTIME_POLICY_SNAPSHOT_INVALID"
    assert exc.value.message == "RUNTIME_POLICY_SNAPSHOT_INVALID"


@pytest.mark.asyncio
async def test_create_run_rejects_second_active_run(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    first = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="first",
    )

    with pytest.raises(HTTPException) as exc:
        await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=agent.id,
            context=unit_context(agent.user_id),
            source="chat",
            input_preview="second",
        )

    assert first.is_active is True
    assert first.status == "queued"
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_create_run_translates_active_unique_race_to_conflict(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    await db.commit()

    async def raise_active_unique_violation(*_args, **_kwargs) -> None:
        raise IntegrityError(
            "insert conversation_runs",
            {},
            Exception("UNIQUE constraint failed: conversation_runs.conversation_id"),
        )

    monkeypatch.setattr(db, "flush", raise_active_unique_violation)

    with pytest.raises(HTTPException) as exc:
        await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=agent.id,
            context=unit_context(agent.user_id),
            source="chat",
            input_preview="racing request",
        )

    assert exc.value.status_code == 409
    assert exc.value.detail == "Conversation already has an active run"


@pytest.mark.asyncio
async def test_completion_does_not_mark_a_transferred_conversation_unread(db: AsyncSession) -> None:
    agent, conv = await _seed_agent_and_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conv.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="hello",
    )
    run.run_source = "CHAT"
    await conversation_run_service.transition_run(db, run, "running")
    new_owner = User(id=uuid.uuid4(), email="recipient@example.com", name="Recipient")
    db.add(new_owner)
    await db.flush()
    conv.user_id = new_owner.id
    await db.flush()

    await conversation_run_service.transition_run(db, run, "completed")
    await db.refresh(conv)
    assert conv.unread_count == 0
    assert conv.last_unread_at is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status", "source", "expected"),
    [
        ("completed", "CHAT", 1),
        ("failed", "CHAT", 0),
        ("interrupted", "CHAT", 0),
        ("completed", "TRIGGER", 0),
    ],
)
async def test_personal_completion_signal(db: AsyncSession, status, source, expected) -> None:
    from app.services.chat.conversation_mutations import mark_conversation_read
    from app.services.chat.conversation_pages import list_global_conversations_page

    agent, conv = await _seed_agent_and_conversation(db)
    context = unit_context(agent.user_id)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conv.id,
        agent_id=agent.id,
        context=context,
        source="chat",
        input_preview="hello",
    )
    run.run_source = source
    await conversation_run_service.transition_run(db, run, "running")
    await conversation_run_service.transition_run(db, run, status)
    await db.refresh(conv)
    assert conv.unread_count == expected
    if not expected:
        return
    assert conv.last_unread_at == run.completed_at
    assert conv.last_activity_at.replace(tzinfo=None) == run.completed_at
    rows, _, _ = await list_global_conversations_page(db, context, limit=5, unread_only=True)
    assert [r.id for r in rows] == [conv.id]
    await mark_conversation_read(db, conv.id, context)
    with pytest.raises(ValueError, match="Invalid run status transition"):
        await conversation_run_service.transition_run(db, run, "completed")
    rows, _, _ = await list_global_conversations_page(db, context, limit=5, unread_only=True)
    assert not rows


@pytest.mark.asyncio
async def test_transition_completed_clears_active(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="hello",
    )

    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="worker-a")
    await conversation_run_service.transition_run(db, run, "completed")

    assert run.status == "completed"
    assert run.is_active is False
    assert run.completed_at is not None
    assert run.worker_instance_id == "worker-a"


@pytest.mark.asyncio
async def test_terminal_run_cannot_transition_to_running(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview=None,
    )
    await conversation_run_service.transition_run(db, run, "failed", error_code="boom")

    with pytest.raises(ValueError, match="Invalid run status transition"):
        await conversation_run_service.transition_run(db, run, "running")


@pytest.mark.asyncio
async def test_canceling_can_transition_to_canceled(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="cancel me",
    )

    await conversation_run_service.transition_run(db, run, "running")
    await conversation_run_service.transition_run(db, run, "canceling")
    await conversation_run_service.transition_run(db, run, "canceled")

    assert run.status == "canceled"
    assert run.is_active is False
    assert run.cancel_requested_at is not None
    assert run.cancellation_acknowledged_at is None
    assert run.completed_at is not None


@pytest.mark.asyncio
async def test_interrupted_is_terminal_and_resume_creates_new_run(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    interrupted = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="needs approval",
    )
    await conversation_run_service.transition_run(
        db,
        interrupted,
        "running",
    )
    await conversation_run_service.transition_run(
        db,
        interrupted,
        "interrupted",
        interrupt_id="intr-1",
    )

    resumed = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="resume",
        input_preview="approve",
        parent_run_id=interrupted.id,
        interrupt_id="intr-1",
    )

    assert interrupted.is_active is False
    assert interrupted.status == "interrupted"
    assert resumed.parent_run_id == interrupted.id
    assert resumed.status == "queued"
    assert resumed.is_active is True


@pytest.mark.asyncio
async def test_resume_requires_latest_interrupted_parent_run(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    older = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="older",
    )
    await conversation_run_service.transition_run(db, older, "running")
    await conversation_run_service.transition_run(db, older, "interrupted", interrupt_id="old")
    newer = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="newer",
    )
    await conversation_run_service.transition_run(db, newer, "running")
    await conversation_run_service.transition_run(db, newer, "interrupted", interrupt_id="new")

    with pytest.raises(HTTPException) as exc:
        await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=agent.id,
            context=unit_context(agent.user_id),
            source="resume",
            input_preview="resume old",
            parent_run_id=older.id,
            interrupt_id="old",
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_resume_rejects_mismatched_interrupt_id(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    interrupted = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="needs approval",
    )
    await conversation_run_service.transition_run(db, interrupted, "running")
    await conversation_run_service.transition_run(
        db,
        interrupted,
        "interrupted",
        interrupt_id="expected",
    )

    with pytest.raises(HTTPException) as exc:
        await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=agent.id,
            context=unit_context(agent.user_id),
            source="resume",
            input_preview="approve",
            parent_run_id=interrupted.id,
            interrupt_id="wrong",
        )

    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_resume_rejects_interrupted_parent_that_already_has_resume_child(
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    interrupted = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="needs approval",
    )
    await conversation_run_service.transition_run(db, interrupted, "running")
    await conversation_run_service.transition_run(
        db,
        interrupted,
        "interrupted",
        interrupt_id="approval-1",
    )
    first_resume = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="resume",
        input_preview=None,
        parent_run_id=interrupted.id,
        interrupt_id="approval-1",
    )
    await conversation_run_service.transition_run(db, first_resume, "running")
    await conversation_run_service.transition_run(db, first_resume, "completed")

    with pytest.raises(HTTPException) as exc:
        await conversation_run_service.create_run(
            db,
            conversation_id=conversation.id,
            agent_id=agent.id,
            context=unit_context(agent.user_id),
            source="resume",
            input_preview=None,
            parent_run_id=interrupted.id,
            interrupt_id="approval-1",
        )

    assert exc.value.status_code == 409
    assert (
        await conversation_run_service.current_run_for_conversation(
            db, conversation_id=conversation.id, context=unit_context(TEST_USER_ID)
        )
        is None
    )


@pytest.mark.asyncio
async def test_get_active_run_is_ownership_scoped(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="visible",
    )

    assert (
        await conversation_run_service.get_active_run(
            db,
            conversation_id=conversation.id,
            context=unit_context(agent.user_id),
        )
    ) == run
    await ensure_unit_scope(
        db,
        CurrentUser(
            id=uuid.UUID("00000000-0000-0000-0000-000000000099"),
            email="other-run@test.local",
            name="Other Run User",
        ),
    )
    assert (
        await conversation_run_service.get_active_run(
            db,
            conversation_id=conversation.id,
            context=unit_context(uuid.UUID("00000000-0000-0000-0000-000000000099")),
        )
        is None
    )


@pytest.mark.asyncio
async def test_db_rejects_two_active_runs_for_same_conversation(db: AsyncSession) -> None:
    agent, conversation = await _seed_agent_and_conversation(db)
    db.add_all(
        [
            ConversationRun(
                conversation_id=conversation.id,
                agent_id=agent.id,
                user_id=agent.user_id,
                source="chat",
                status="running",
                is_active=True,
            ),
            ConversationRun(
                conversation_id=conversation.id,
                agent_id=agent.id,
                user_id=agent.user_id,
                source="chat",
                status="queued",
                is_active=True,
            ),
        ]
    )

    with pytest.raises(IntegrityError):
        await db.flush()


@pytest.mark.asyncio
async def test_active_runs_for_conversations_batches_by_ids(db: AsyncSession) -> None:
    agent, first = await _seed_agent_and_conversation(db, conversation_title="first")
    second = Conversation(
        agent_id=agent.id,
        title="second",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    db.add(second)
    await db.flush()
    first_run = await conversation_run_service.create_run(
        db,
        conversation_id=first.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="first",
    )
    second_run = await conversation_run_service.create_run(
        db,
        conversation_id=second.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="second",
    )

    active = await conversation_run_service.active_runs_for_conversations(
        db, [first.id, second.id, uuid.uuid4()], context=unit_context(TEST_USER_ID)
    )

    assert active == {first.id: first_run, second.id: second_run}
    assert set((await db.execute(select(ConversationRun))).scalars().all()) == {
        first_run,
        second_run,
    }


@pytest.mark.asyncio
async def test_mark_stale_active_runs_only_marks_old_active_runs(db: AsyncSession) -> None:
    agent, stale_conversation = await _seed_agent_and_conversation(
        db,
        conversation_title="stale run",
    )
    stale = await conversation_run_service.create_run(
        db,
        conversation_id=stale_conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="old",
    )
    await conversation_run_service.transition_run(
        db,
        stale,
        "running",
        worker_instance_id="worker-a",
    )
    stale.heartbeat_at = run_utc_now_naive() - timedelta(minutes=20)

    fresh_conversation = Conversation(
        agent_id=agent.id,
        title="fresh run",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    db.add(fresh_conversation)
    await db.flush()
    fresh = await conversation_run_service.create_run(
        db,
        conversation_id=fresh_conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="fresh",
    )
    await conversation_run_service.transition_run(
        db,
        fresh,
        "running",
        worker_instance_id="worker-a",
    )
    fresh.heartbeat_at = run_utc_now_naive()

    marked = await conversation_run_service.mark_stale_active_runs(
        db,
        stale_before=run_utc_now_naive() - timedelta(minutes=5),
        worker_instance_id="worker-a",
        include_workerless=True,
    )

    assert marked == 1
    assert stale.status == "stale"
    assert stale.is_active is False
    assert stale.error_code == "stale_heartbeat"
    assert fresh.status == "running"
    assert fresh.is_active is True


@pytest.mark.asyncio
async def test_mark_stale_active_runs_scopes_to_conversation(db: AsyncSession) -> None:
    agent, target_conversation = await _seed_agent_and_conversation(
        db,
        conversation_title="target sweep",
    )
    target = await conversation_run_service.create_run(
        db,
        conversation_id=target_conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="target",
    )
    await conversation_run_service.transition_run(
        db,
        target,
        "running",
        worker_instance_id="worker-a",
    )
    target.heartbeat_at = run_utc_now_naive() - timedelta(minutes=20)

    other_conversation = Conversation(
        agent_id=agent.id,
        title="other sweep",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    db.add(other_conversation)
    await db.flush()
    other = await conversation_run_service.create_run(
        db,
        conversation_id=other_conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="other",
    )
    await conversation_run_service.transition_run(
        db,
        other,
        "running",
        worker_instance_id="worker-a",
    )
    other.heartbeat_at = run_utc_now_naive() - timedelta(minutes=20)

    marked = await conversation_run_service.mark_stale_active_runs(
        db,
        stale_before=run_utc_now_naive() - timedelta(minutes=5),
        worker_instance_id="worker-a",
        include_workerless=True,
        conversation_id=target_conversation.id,
    )

    assert marked == 1
    assert target.status == "stale"
    assert other.status == "running"
    assert other.is_active is True


@pytest.mark.asyncio
async def test_mark_stale_active_runs_finalizes_trace_and_artifacts(
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_and_conversation(
        db,
        conversation_title="stale artifacts",
    )
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="artifact run",
    )
    await conversation_run_service.transition_run(
        db,
        run,
        "running",
        worker_instance_id="dead-worker",
    )
    run.heartbeat_at = run_utc_now_naive() - timedelta(minutes=20)
    record = MessageEvent(
        conversation_id=conversation.id,
        assistant_msg_id=str(run.id),
        events=[],
        last_event_id=None,
        status="streaming",
    )
    artifact = ConversationArtifact(
        user_id=agent.user_id,
        agent_id=agent.id,
        conversation_id=conversation.id,
        assistant_msg_id=str(run.id),
        logical_path="reports/demo.docx",
        display_name="demo.docx",
        extension="docx",
        mime_type="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        artifact_kind="document",
        size_bytes=12,
        sha256="0" * 64,
        status="ready",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add_all([record, artifact])
    await db.flush()

    marked = await conversation_run_service.mark_stale_active_runs(
        db,
        stale_before=run_utc_now_naive() - timedelta(minutes=5),
        worker_instance_id=None,
        include_workerless=True,
    )

    assert marked == 1
    assert run.status == "stale"
    assert record.status == "failed"
    assert record.completed_at is not None
    assert artifact.status == "failed"
