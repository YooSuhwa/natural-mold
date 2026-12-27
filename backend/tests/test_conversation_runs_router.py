from __future__ import annotations

import uuid
from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime
from datetime import timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import event_names
from app.agent_runtime.run_metrics import RunMetricsSnapshot
from app.dependencies import CurrentUser
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_artifact import ConversationArtifact
from app.models.model import Model
from app.models.user import User
from app.services import conversation_run_service, trace_storage
from app.services.conversation_run_metrics_service import persist_run_metrics
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    ensure_unit_scope,
    unit_context,
)
from tests.conftest import TEST_USER_ID


async def _seed_agent_conversation(
    db: AsyncSession,
    *,
    user_id: uuid.UUID = TEST_USER_ID,
    email: str = "run-router@test.local",
    title: str = "Router run",
) -> tuple[Agent, Conversation]:
    user = User(id=user_id, email=email, name="Run Router User")
    db.add(user)
    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()
    await ensure_unit_scope(db, CurrentUser(id=user.id, email=user.email, name=user.name))
    agent = Agent(
        user_id=user.id,
        name="Run Router Agent",
        system_prompt="You are helpful.",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()
    conversation = Conversation(
        agent_id=agent.id,
        title=title,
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
async def test_active_run_endpoint_returns_active_run(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="active run",
    )
    await db.commit()

    resp = await client.get(f"/api/conversations/{conversation.id}/runs/active")

    assert resp.status_code == 200
    body = resp.json()
    assert body["id"] == str(run.id)
    assert body["conversation_id"] == str(conversation.id)
    assert body["status"] == "queued"
    assert body["source"] == "chat"
    assert body["runtime_policy_version"] == 1
    assert body["runtime_policy_hash"] == run.runtime_policy_hash
    assert body["runtime_policy_source"] == "legacy_compat"
    assert "runtime_policy_snapshot" not in body


@pytest.mark.asyncio
async def test_run_detail_returns_not_found_for_other_conversation(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, first = await _seed_agent_conversation(db, title="first")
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
    run = await conversation_run_service.create_run(
        db,
        conversation_id=first.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="first",
    )
    await db.commit()

    resp = await client.get(f"/api/conversations/{second.id}/runs/{run.id}")

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_run_detail_returns_not_found_for_other_user(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    other_user_id = uuid.UUID("00000000-0000-0000-0000-000000000099")
    agent, conversation = await _seed_agent_conversation(
        db,
        user_id=other_user_id,
        email="other-run-router@test.local",
    )
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="hidden",
    )
    await db.commit()

    resp = await client.get(f"/api/conversations/{conversation.id}/runs/{run.id}")

    assert resp.status_code == 404


@pytest.mark.asyncio
async def test_owned_run_detail_reloads_persisted_metrics(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="measured",
    )
    await persist_run_metrics(
        db,
        run_id=run.id,
        snapshot=RunMetricsSnapshot(
            terminal_state="completed",
            elapsed_ms=2_500.0,
            ttft_ms=300.0,
            generation_ms=1_200.0,
            tokens_per_second=5.0,
            prompt_tokens=20,
            completion_tokens=6,
            cache_creation_tokens=0,
            cache_read_tokens=4,
            estimated_cost=0.004,
            usage_complete=True,
            root_tool_calls=1,
            descendant_tool_calls=0,
            root_subagent_calls=0,
            descendant_subagent_calls=0,
            activity=(),
            activity_truncated=False,
        ),
    )
    await db.commit()

    response = await client.get(f"/api/conversations/{conversation.id}/runs/{run.id}")

    assert response.status_code == 200
    metrics = response.json()["metrics"]
    assert metrics["elapsed_ms"] == 2_500.0
    assert metrics["prompt_tokens"] == 20
    assert metrics["completion_tokens"] == 6
    assert metrics["usage_complete"] is True


@pytest.mark.asyncio
async def test_conversation_page_includes_active_run(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="visible in list",
    )
    await db.commit()

    resp = await client.get(f"/api/agents/{agent.id}/conversations/page")

    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["id"] == str(conversation.id)
    assert item["active_run"]["id"] == str(run.id)
    assert item["active_run"]["status"] == "queued"


@pytest.mark.asyncio
async def test_messages_envelope_includes_active_run(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="direct refresh",
    )
    await db.commit()

    resp = await client.get(f"/api/conversations/{conversation.id}/messages")

    assert resp.status_code == 200
    body = resp.json()
    assert body["messages"] == []
    assert body["active_run"]["id"] == str(run.id)
    assert body["latest_run"]["id"] == str(run.id)


@pytest.mark.asyncio
async def test_messages_envelope_reports_canceled_latest_run(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """취소된 run 은 active_run 에서 사라지지만 latest_run 으로는 보여야 한다.

    프론트가 refetch/새로고침 후에도 "중단됨" notice 를 durable 하게 렌더하는
    근거 데이터 — active_run 만 있으면 terminal 상태가 유실된다.
    """
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="will be canceled",
    )
    await conversation_run_service.transition_run(db, run, "canceling")
    await conversation_run_service.transition_run(db, run, "canceled")
    await db.commit()

    resp = await client.get(f"/api/conversations/{conversation.id}/messages")

    assert resp.status_code == 200
    body = resp.json()
    assert body["active_run"] is None
    assert body["latest_run"]["id"] == str(run.id)
    assert body["latest_run"]["status"] == "canceled"


@pytest.mark.asyncio
async def test_messages_envelope_latest_run_prefers_newest(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """취소 이후 새 turn 이 완료되면 latest_run 은 최신 run 을 가리킨다."""
    agent, conversation = await _seed_agent_conversation(db)
    canceled = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="first turn",
    )
    await conversation_run_service.transition_run(db, canceled, "canceling")
    await conversation_run_service.transition_run(db, canceled, "canceled")
    completed = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="second turn",
    )
    completed.created_at = canceled.created_at + timedelta(seconds=1)
    await conversation_run_service.transition_run(db, completed, "running")
    await conversation_run_service.transition_run(db, completed, "completed")
    await db.commit()

    resp = await client.get(f"/api/conversations/{conversation.id}/messages")

    assert resp.status_code == 200
    body = resp.json()
    assert body["latest_run"]["id"] == str(completed.id)
    assert body["latest_run"]["status"] == "completed"


@pytest.mark.asyncio
async def test_conversation_page_includes_latest_interrupted_run_for_action_required(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="needs action",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="test")
    await conversation_run_service.transition_run(db, run, "interrupted", interrupt_id="hitl-1")
    await db.commit()

    resp = await client.get(f"/api/agents/{agent.id}/conversations/page")

    assert resp.status_code == 200
    item = resp.json()["items"][0]
    assert item["id"] == str(conversation.id)
    assert item["active_run"]["id"] == str(run.id)
    assert item["active_run"]["status"] == "interrupted"


@pytest.mark.asyncio
async def test_messages_envelope_includes_interrupted_run_for_action_required(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="needs action",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="test")
    await conversation_run_service.transition_run(db, run, "interrupted", interrupt_id="hitl-1")
    await db.commit()

    resp = await client.get(f"/api/conversations/{conversation.id}/messages")

    assert resp.status_code == 200
    body = resp.json()
    assert body["active_run"]["id"] == str(run.id)
    assert body["active_run"]["status"] == "interrupted"


@pytest.mark.asyncio
async def test_cancel_endpoint_returns_existing_canceling_status_without_second_path(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="already canceling",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="lost")
    await conversation_run_service.transition_run(db, run, "canceling")
    await db.commit()

    resp = await client.post(f"/api/conversations/{conversation.id}/runs/{run.id}/cancel")

    assert resp.status_code == 200
    assert resp.json()["status"] == "canceling"
    await db.refresh(run)
    assert run.status == "canceling"


@pytest.mark.asyncio
async def test_cancel_endpoint_waits_for_owner_ack_when_worker_task_is_missing(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="lost worker cancel",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="lost")
    await trace_storage.append_events(
        db,
        conversation_id=conversation.id,
        assistant_msg_id=str(run.id),
        events_chunk=[
            {
                "id": f"{run.id}-start",
                "event": event_names.MESSAGE_START,
                "data": {"id": str(run.id), "role": "assistant"},
            }
        ],
        status="streaming",
    )
    db.add(
        ConversationArtifact(
            user_id=agent.user_id,
            agent_id=agent.id,
            conversation_id=conversation.id,
            assistant_msg_id=str(run.id),
            logical_path="report.md",
            display_name="report.md",
            mime_type="text/markdown",
            artifact_kind="markdown",
            size_bytes=12,
            sha256="a" * 64,
            status="ready",
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
        )
    )
    await db.commit()

    resp = await client.post(f"/api/conversations/{conversation.id}/runs/{run.id}/cancel")

    assert resp.status_code == 200
    assert resp.json()["status"] == "canceling"
    await db.refresh(run)
    await db.refresh(conversation)
    assert run.status == "canceling"
    assert run.is_active is True
    assert run.cancel_reason == "stop"
    assert run.cancellation_acknowledged_at is None
    assert conversation.queue_paused is True

    record = await trace_storage.get_trace_by_msg_id(db, str(run.id))
    assert record is not None
    assert record.status == "streaming"
    assert not any(evt.get("event") == event_names.MESSAGE_END for evt in record.events)

    artifact = (
        await db.execute(
            select(ConversationArtifact).where(ConversationArtifact.assistant_msg_id == str(run.id))
        )
    ).scalar_one()
    assert artifact.status == "ready"


@pytest.mark.asyncio
async def test_cancel_endpoint_returns_terminal_status_without_restarting_work(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="already done",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="test")
    await conversation_run_service.transition_run(db, run, "completed")
    await db.commit()

    resp = await client.post(f"/api/conversations/{conversation.id}/runs/{run.id}/cancel")

    assert resp.status_code == 200
    assert resp.json()["status"] == "completed"
    await db.refresh(run)
    assert run.status == "completed"


async def test_run_shows_the_model_that_charged_it_not_the_current_agent_choice(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_gate import metadata
    from app.conversation_gate.policy import GatePolicy
    from app.models.token_usage import TokenUsage

    agent, conversation = await _seed_agent_conversation(db)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation.id,
        agent_id=agent.id,
        context=unit_context(agent.user_id),
        source="chat",
        input_preview="hello",
    )
    usage = TokenUsage(
        tenant_id=conversation.tenant_id,
        org_id=conversation.org_id,
        caller_user_id=conversation.user_id,
        agent_id=agent.id,
        conversation_id=conversation.id,
        run_id=run.id,
        model_name="registered-mini",
        prompt_tokens=5,
        completion_tokens=4,
        total_tokens=9,
    )
    db.add(usage)
    await db.commit()
    response = await client.get(f"/api/conversations/{conversation.id}/runs/{run.id}")
    assert response.status_code == 200, response.text
    assert response.json()["model_name"] == "registered-mini"
    from app.models.spend_event import SpendEvent

    alternate = Model(provider="openai", model_name="backup-chat", display_name="Backup")
    db.add(alternate)
    await db.flush()
    db.add(
        SpendEvent(
            tenant_id=conversation.tenant_id,
            org_id=conversation.org_id,
            user_id=conversation.user_id,
            agent_id=agent.id,
            model_id=alternate.id,
            usage_id=usage.id,
            settled_at=_fixture_datetime.now(_FIXTURE_UTC),
            purpose="chat",
            event_id=uuid.uuid4(),
        )
    )
    await db.commit()

    async def enforced(*args):
        return GatePolicy(tenant_id=conversation.tenant_id, mode="enforce")

    monkeypatch.setattr(metadata, "conversation_output_policy", enforced)
    after = await client.get(f"/api/conversations/{conversation.id}/runs/{run.id}")
    assert after.json()["model_name"] == "backup-chat"
    alternate.model_name = "model/.moldy-offload/id"
    await db.commit()
    private = await client.get(f"/api/conversations/{conversation.id}/runs/{run.id}")
    assert private.status_code == 200
    assert private.json()["model_name"] is None
