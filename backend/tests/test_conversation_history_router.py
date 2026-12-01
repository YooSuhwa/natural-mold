from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.constants import START
from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import checkpointer
from app.auth.jwt import create_access_token
from app.config import settings
from app.dependencies import CurrentUser
from app.models.conversation import Conversation
from app.models.conversation_history import ConversationHistoryCheckpoint, ConversationHistoryEvent
from app.models.token_usage import TokenUsage
from app.schemas.conversation_history import JsonValue
from app.schemas.conversation_run import ConversationRunHistoryResponse, ConversationRunResponse
from tests.authz.g03_support import ag_ui_run_input
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, ensure_unit_scope
from tests.conftest import TEST_USER_ID, seed_agent
from tests.conversation_history_fixture import seed_purged_history


@dataclass(frozen=True, slots=True)
class PurgedHistoryTestContext:
    client: AsyncClient
    db: AsyncSession
    storage: Path


@dataclass(frozen=True, slots=True)
class LifecycleScenario:
    lifecycle: str
    read_only: bool


@pytest.fixture
async def history_http(client: AsyncClient, db: AsyncSession) -> tuple[AsyncClient, AsyncSession]:
    await ensure_unit_scope(
        db, CurrentUser(id=TEST_USER_ID, email="test@test.com", name="History owner")
    )
    await db.commit()
    client.cookies.set(settings.cookie_name_access, create_access_token(TEST_USER_ID))
    return client, db


@pytest.fixture
def purged_history_context(
    history_http: tuple[AsyncClient, AsyncSession],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> PurgedHistoryTestContext:
    monkeypatch.setattr(settings, "artifact_storage_dir", str(tmp_path))
    return PurgedHistoryTestContext(*history_http, tmp_path)


def test_history_run_dto_is_nullable_without_weakening_execution_dto() -> None:
    # Given: a retained run projection whose deleted Agent foreign key is null.
    payload = {
        "id": uuid4(),
        "conversation_id": uuid4(),
        "agent_id": None,
        "user_id": TEST_USER_ID,
        "source": "chat",
        "status": "completed",
        "is_active": False,
        "retry_count": 0,
        "created_at": datetime.now(UTC),
        "updated_at": datetime.now(UTC),
    }

    # Then: history accepts the retained reference, while execution remains strict.
    assert ConversationRunHistoryResponse.model_validate(payload).agent_id is None
    with pytest.raises(ValidationError):
        ConversationRunResponse.model_validate(payload)


@pytest.mark.asyncio
async def test_lifecycle_history_returns_complete_purged_manifest_and_recorded_rows(
    purged_history_context: PurgedHistoryTestContext,
) -> None:
    # Given: a purged, directly owned Conversation with detached historical rows.
    client = purged_history_context.client
    db = purged_history_context.db
    seeded = await seed_purged_history(db, purged_history_context.storage)
    conversation_id = seeded.conversation_id
    run_id = seeded.run_id
    artifact_id = seeded.artifact_id
    base = f"/api/conversations/{conversation_id}"
    snapshot = await client.get(f"{base}/ag-ui/snapshot", params={"display": "true"})
    assert snapshot.status_code == 200, snapshot.text
    body = snapshot.json()
    assert body["threadId"] == str(conversation_id) and body["checkpointId"] == "retained-tip"
    assert [(msg["role"], msg["content"]) for msg in body["messages"]] == [("user", "[REDACTED]")]

    detail = await client.get(base)
    assert detail.status_code == 200, detail.text
    assert (
        detail.json()["agent_id"] is None
        and detail.json()["agent_name_snapshot"] == "Recorded Agent"
    )

    messages = await client.get(f"{base}/messages")
    traces = await client.get(f"/api/conversations/{conversation_id}/traces")
    active_run = await client.get(f"/api/conversations/{conversation_id}/runs/active")
    run_detail = await client.get(f"/api/conversations/{conversation_id}/runs/{run_id}")
    inputs = await client.get(f"/api/conversations/{conversation_id}/run-inputs")
    files = await client.get(f"/api/conversations/{conversation_id}/files")
    artifact_detail = await client.get(
        f"/api/conversations/{conversation_id}/artifacts/{artifact_id}"
    )
    download = await client.get(
        f"/api/conversations/{conversation_id}/artifacts/{artifact_id}/download"
    )
    message_mutation = await client.post(
        f"{base}/ag-ui/runs", json=ag_ui_run_input(conversation_id)
    )

    assert messages.status_code == 200, messages.text
    assert messages.json()["messages"][0]["content"] == "[REDACTED]"
    assert messages.json()["latest_run"]["agent_id"] is None
    usage = (await db.scalars(select(TokenUsage).where(TokenUsage.run_id == run_id))).one()
    assert float(usage.estimated_cost or 0) == 0.123456
    assert traces.status_code == 200, traces.text
    assert traces.json()[0]["events"][0]["data"]["content"] == "[REDACTED]"
    assert active_run.status_code == 200, active_run.text
    assert active_run.json() is None
    assert run_detail.status_code == 200, run_detail.text
    assert run_detail.json()["agent_id"] is None
    assert run_detail.json()["metrics"]["estimated_cost"] == 0.12345678
    assert inputs.status_code == 200, inputs.text
    assert inputs.json()["items"][0]["revision"] == 2
    assert files.status_code == 200, files.text
    assert {item["size_bytes"] for item in files.json()} == {11, 17}
    assert artifact_detail.status_code == 200, artifact_detail.text
    assert artifact_detail.json()["agent_name"] == "Recorded Agent"
    assert download.status_code == 200, download.text
    assert download.content == b"retained-history!"
    assert message_mutation.status_code == 409, message_mutation.text
    assert message_mutation.json()["error"]["code"] == "AGENT_ARCHIVED"


@pytest.mark.asyncio
async def test_legacy_retained_checkpoint_hides_pending_input_on_read(
    purged_history_context: PurgedHistoryTestContext,
) -> None:
    scenario = purged_history_context
    seeded = await seed_purged_history(scenario.db, scenario.storage)
    checkpoint = await scenario.db.scalar(
        select(ConversationHistoryCheckpoint).where(
            ConversationHistoryCheckpoint.conversation_id == seeded.conversation_id
        )
    )
    assert checkpoint is not None
    checkpoint.channel_values = {
        **checkpoint.channel_values,
        START: {"messages": ["private-input"]},
    }
    await scenario.db.commit()

    base = f"/api/conversations/{seeded.conversation_id}"
    snapshot = await scenario.client.get(f"{base}/ag-ui/snapshot")
    page = await scenario.client.get(f"{base}/ag-ui/history-page")
    for response in (snapshot, page):
        assert response.status_code == 200, response.text
        assert "private-input" not in response.text
    body = snapshot.json()
    assert body["checkpointId"] == "retained-tip" and body["interrupts"] == []
    assert body["messages"][0]["content"] == "[REDACTED]"
    assert page.json()["history"]["messages"] == body["messages"]
    await scenario.db.refresh(checkpoint)
    assert checkpoint.channel_values[START] == {"messages": ["private-input"]}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "invalid_values",
    [
        {"messages": ["malformed"]},
        {"branch": ["malformed"]},
        {"branch": "malformed"},
    ],
)
async def test_purged_state_rejects_malformed_retained_checkpoint(
    purged_history_context: PurgedHistoryTestContext,
    invalid_values: dict[str, JsonValue],
) -> None:
    # Given: a complete manifest whose retained checkpoint violates its typed contract.
    scenario = purged_history_context
    seeded = await seed_purged_history(scenario.db, scenario.storage)
    await scenario.db.execute(
        update(ConversationHistoryCheckpoint)
        .where(ConversationHistoryCheckpoint.conversation_id == seeded.conversation_id)
        .values(**invalid_values)
    )
    await scenario.db.commit()

    response = await scenario.client.get(
        f"/api/conversations/{seeded.conversation_id}/ag-ui/snapshot"
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CONVERSATION_HISTORY_INCOMPLETE"


@pytest.mark.asyncio
async def test_purged_trace_rejects_malformed_retained_event(
    purged_history_context: PurgedHistoryTestContext,
) -> None:
    # Given: a complete manifest whose retained trace event is not an event object.
    scenario = purged_history_context
    seeded = await seed_purged_history(scenario.db, scenario.storage)
    await scenario.db.execute(
        update(ConversationHistoryEvent)
        .where(ConversationHistoryEvent.conversation_id == seeded.conversation_id)
        .values(events=["malformed"])
    )
    await scenario.db.commit()

    # When: the owner reads retained traces.
    response = await scenario.client.get(f"/api/conversations/{seeded.conversation_id}/traces")

    # Then: the invalid manifest fails through a typed conflict envelope.
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "CONVERSATION_HISTORY_INVALID"


@pytest.mark.asyncio
async def test_agentless_history_denies_foreign_conversation(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    # Given: purged history owned by another private actor.
    conversation = Conversation(
        agent_id=None,
        user_id=uuid4(),
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        agent_name_snapshot="Foreign",
        agent_lifecycle_state="purged",
        agent_purged_at=datetime.now(UTC),
        last_activity_at=datetime.now(UTC),
    )
    db.add(conversation)
    await db.commit()

    await ensure_unit_scope(
        db, CurrentUser(id=TEST_USER_ID, email="test@test.com", name="History owner")
    )
    await db.commit()
    client.cookies.set(settings.cookie_name_access, create_access_token(TEST_USER_ID))
    foreign_run_id = uuid4()
    foreign_artifact_id = uuid4()
    probes = [
        f"/api/conversations/{conversation.id}/ag-ui/history-page",
        f"/api/conversations/{conversation.id}/messages",
        f"/api/conversations/{conversation.id}/ag-ui/snapshot",
        f"/api/conversations/{conversation.id}/traces",
        f"/api/conversations/{conversation.id}/runs/active",
        f"/api/conversations/{conversation.id}/runs/{foreign_run_id}",
        f"/api/conversations/{conversation.id}/run-inputs",
        f"/api/conversations/{conversation.id}/files",
        f"/api/conversations/{conversation.id}/artifacts/{foreign_artifact_id}",
        f"/api/conversations/{conversation.id}/artifacts/{foreign_artifact_id}/download",
    ]

    # When: the current owner probes every retained-history reader.
    responses = [await client.get(path) for path in probes]

    # Then: every boundary returns the same enumeration-safe not-found response.
    assert [response.status_code for response in responses] == [404] * len(probes)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "scenario",
    [LifecycleScenario("active", False), LifecycleScenario("archived", True)],
)
async def test_lifecycle_history_keeps_stable_live_and_archived_envelopes(
    client: AsyncClient,
    db: AsyncSession,
    scenario: LifecycleScenario,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Given: a live Agent whose current name differs from the Conversation snapshot.
    _, _, agent = await seed_agent(db, name="Renamed current agent")
    archived_at = datetime.now(UTC) if scenario.lifecycle == "archived" else None
    monkeypatch.setattr(checkpointer, "_checkpointer", InMemorySaver())
    conversation = Conversation(
        agent_id=agent.id,
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        agent_name_snapshot="Recorded at creation",
        agent_lifecycle_state=scenario.lifecycle,
        agent_archived_at_snapshot=archived_at,
        title=f"{scenario.lifecycle} history",
        last_activity_at=datetime.now(UTC),
    )
    db.add(conversation)
    await db.commit()

    client.cookies.set(settings.cookie_name_access, create_access_token(TEST_USER_ID))
    endpoint = f"/api/conversations/{conversation.id}"
    snapshot = await client.get(f"{endpoint}/ag-ui/snapshot")
    assert snapshot.status_code == 200, snapshot.text
    assert snapshot.json()["threadId"] == str(conversation.id)
    assert snapshot.json()["messages"] == []
    detail = await client.get(endpoint)
    assert detail.status_code == 200, detail.text
    assert detail.json()["agent_id"] == str(agent.id)
    assert detail.json()["agent_name_snapshot"] == "Recorded at creation"
