from __future__ import annotations

import time
import uuid
from datetime import UTC as _FIXTURE_UTC
from datetime import datetime as _fixture_datetime

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.protocol_events import stored_protocol_event
from app.agent_runtime.runtime_policy import LEGACY_RUNTIME_POLICY
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import live_proof
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.message_event import MessageEvent
from app.models.model import Model
from app.models.user import User
from app.services import conversation_run_queue_worker, conversation_run_service
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID


async def _seed_protocol_conversation(db: AsyncSession) -> Conversation:
    user = await db.get(User, TEST_USER_ID)
    if user is None:
        user = User(id=TEST_USER_ID, email="protocol@test.dev", name="Protocol User")
        db.add(user)

    model = Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o")
    db.add(model)
    await db.flush()

    agent = Agent(
        user_id=user.id,
        name="Protocol Agent",
        system_prompt="You are helpful.",
        model_id=model.id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(agent)
    await db.flush()

    conversation = Conversation(
        agent_id=agent.id,
        title="Protocol Conversation",
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=agent.user_id,
        agent_name_snapshot=agent.name,
        last_activity_at=_fixture_datetime.now(_FIXTURE_UTC),
    )
    db.add(conversation)
    await db.commit()
    return conversation


@pytest.mark.asyncio
async def test_input_respond_command_starts_langgraph_resume_run(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    parent_run = ConversationRun(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        source="chat",
        status="interrupted",
        is_active=False,
        interrupt_id="intr-1",
    )
    db.add(parent_run)
    await db.commit()
    started = {}

    async def fake_start_conversation_run(**kwargs):
        started.update(kwargs)

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "resume-1",
            "method": "input.respond",
            "params": {
                "namespace": [],
                "interrupt_id": "intr-1",
                "response": {"decisions": [{"type": "approve"}]},
            },
        },
    )

    assert response.status_code == 200
    assert response.headers["x-stream-protocol"] == "langgraph_v3"
    payload = response.json()
    assert payload["type"] == "success"
    assert payload["id"] == "resume-1"
    assert payload["result"]["thread_id"] == str(conversation.id)
    assert uuid.UUID(payload["result"]["run_id"])
    assert response.headers["x-run-id"] == payload["result"]["run_id"]
    assert started["run_id"] == uuid.UUID(payload["result"]["run_id"])
    assert started["conversation_id"] == conversation.id
    assert started["input_payload"] == {"decisions": [{"type": "approve"}]}
    assert started["moldy_source"] == "resume"
    assert started["executor_fn"].__name__ == "resume_agent_stream_langgraph"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["run.start", "input.respond"])
async def test_protocol_commands_preserve_runtime_policy_snapshot_conflict(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    conversation.runtime_policy_snapshot = {"version": 1}
    conversation.runtime_policy_version = 1
    conversation.runtime_policy_hash = LEGACY_RUNTIME_POLICY.policy_hash
    conversation.runtime_policy_source = "legacy_compat"
    if method == "input.respond":
        db.add(
            ConversationRun(
                conversation_id=conversation.id,
                agent_id=conversation.agent_id,
                user_id=TEST_USER_ID,
                source="chat",
                status="interrupted",
                is_active=False,
                interrupt_id="intr-policy",
            )
        )
    await db.commit()

    async def fail_start_conversation_run(**_kwargs):
        raise AssertionError("invalid policy must reject before worker start")

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fail_start_conversation_run,
    )
    params = (
        {"input": {"messages": [{"role": "user", "content": "hello"}]}}
        if method == "run.start"
        else {
            "namespace": [],
            "interrupt_id": "intr-policy",
            "response": {"decisions": [{"type": "approve"}]},
        }
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={"id": "invalid-policy", "method": method, "params": params},
    )

    assert response.status_code == 409
    assert response.json() == {
        "type": "error",
        "id": "invalid-policy",
        "error": {
            "code": "RUNTIME_POLICY_SNAPSHOT_INVALID",
            "message": "RUNTIME_POLICY_SNAPSHOT_INVALID",
        },
    }


@pytest.mark.asyncio
async def test_input_respond_command_preserves_batched_interrupt_responses(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    parent_run_id = uuid.uuid4()
    db.add(
        ConversationRun(
            id=parent_run_id,
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            source="chat",
            status="interrupted",
            is_active=False,
            interrupt_id="intr-a",
        )
    )
    db.add(
        MessageEvent(
            conversation_id=conversation.id,
            assistant_msg_id=str(parent_run_id),
            events=[
                stored_protocol_event(
                    run_id=str(parent_run_id),
                    thread_id=str(conversation.id),
                    seq=1,
                    method="input.requested",
                    namespace=["root"],
                    data={"interrupt_id": "intr-a", "payload": {"question": "A"}},
                ),
                stored_protocol_event(
                    run_id=str(parent_run_id),
                    thread_id=str(conversation.id),
                    seq=2,
                    method="input.requested",
                    namespace=["subgraph:worker"],
                    data={"interrupt_id": "intr-b", "payload": {"question": "B"}},
                ),
            ],
            status="completed",
        )
    )
    await db.commit()
    started = {}

    async def fake_start_conversation_run(**kwargs):
        started.update(kwargs)

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "resume-many",
            "method": "input.respond",
            "params": {
                "responses": [
                    {
                        "namespace": ["subgraph:worker"],
                        "interrupt_id": "intr-b",
                        "response": {"decisions": [{"type": "reject", "message": "no"}]},
                    },
                    {
                        "namespace": ["root"],
                        "interrupt_id": "intr-a",
                        "response": {"decisions": [{"type": "approve"}]},
                    },
                ]
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["type"] == "success"
    assert started["input_payload"] == {
        "intr-a": {"decisions": [{"type": "approve"}]},
        "intr-b": {"decisions": [{"type": "reject", "message": "no"}]},
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("sdk_alias", [False, True])
async def test_input_respond_command_restores_redacted_edit_placeholders(
    sdk_alias: bool,
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    parent_run_id = uuid.uuid4()
    db.add(
        ConversationRun(
            id=parent_run_id,
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            source="chat",
            status="interrupted",
            is_active=False,
            interrupt_id="intr-secret",
        )
    )
    db.add(
        MessageEvent(
            conversation_id=conversation.id,
            assistant_msg_id=str(parent_run_id),
            events=[
                stored_protocol_event(
                    run_id=str(parent_run_id),
                    thread_id=str(conversation.id),
                    seq=1,
                    method="input.requested",
                    namespace=["root"],
                    data={
                        "interrupt_id": "intr-secret",
                        "payload": {
                            "action_requests": [
                                {
                                    "name": "execute_in_skill",
                                    "args": {
                                        "command": "node scripts/create_docx.cjs",
                                        "api_key": "<redacted>",
                                    },
                                }
                            ],
                            "review_configs": [
                                {
                                    "action_name": "execute_in_skill",
                                    "allowed_decisions": ["approve", "edit", "reject"],
                                }
                            ],
                        },
                    },
                )
            ],
            status="completed",
        )
    )
    await db.commit()
    started = {}

    async def fake_raw_pending_actions_by_interrupt(_conversation, _pending_interrupts, **_scope):
        return {
            "intr-secret": [
                {
                    "name": "execute_in_skill",
                    "args": {
                        "command": "node scripts/create_docx.cjs",
                        "api_key": "raw-secret-value",
                    },
                }
            ]
        }

    async def fake_start_conversation_run(**kwargs):
        started.update(kwargs)

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol_resume_redaction._raw_pending_actions_by_interrupt",
        fake_raw_pending_actions_by_interrupt,
    )
    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )

    edited_action = {
        "name": "execute_in_skill",
        "args": {"command": "node scripts/updated_docx.cjs", "api_key": "<redacted>"},
    }
    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "resume-edit-secret",
            "method": "input.respond",
            "params": {
                "namespace": ["root"],
                "interrupt_id": "intr-secret",
                "response": {
                    "decisions": [
                        {
                            "type": "edit",
                            "edited_action": edited_action,
                            **({"editedAction": edited_action} if sdk_alias else {}),
                        }
                    ]
                },
            },
        },
    )

    assert response.status_code == 200
    assert started["input_payload"] == {
        "decisions": [
            {
                "type": "edit",
                "edited_action": {
                    "name": "execute_in_skill",
                    "args": {
                        "command": "node scripts/updated_docx.cjs",
                        "api_key": "raw-secret-value",
                    },
                },
            }
        ]
    }


def test_batched_sdk_edits_only_collapse_equivalent_aliases() -> None:
    from app.routers.conversation_agent_protocol_contracts import AgentCommandParams
    from app.services.conversation_resume_decisions import decision_problem

    edited = {"args": {"field": True}}
    responses = [
        {
            "interrupt_id": str(index),
            "response": {
                "decisions": [{"type": "edit", "edited_action": edited, "editedAction": alias}]
            },
        }
        for index, alias in enumerate((edited, {"args": {"field": 1}}))
    ]
    params = AgentCommandParams.model_validate({"responses": responses})
    assert params.responses is not None
    canonical, ambiguous = (entry.response for entry in params.responses)
    assert canonical == {"decisions": [{"type": "edit", "edited_action": edited}]}
    pending = {
        "action_requests": [{"name": "tool", "args": {}}],
        "review_configs": [{"action_name": "tool", "allowed_decisions": ["edit"]}],
    }
    assert decision_problem(canonical, pending) is None
    assert decision_problem(ambiguous, pending) == (
        "INVALID_RESUME_DECISION",
        "decision 0 has unsupported fields",
        422,
    )


@pytest.mark.asyncio
async def test_input_respond_command_rejects_stale_namespace(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    parent_run_id = uuid.uuid4()
    db.add(
        ConversationRun(
            id=parent_run_id,
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            source="chat",
            status="interrupted",
            is_active=False,
            interrupt_id="intr-1",
        )
    )
    db.add(
        MessageEvent(
            conversation_id=conversation.id,
            assistant_msg_id=str(parent_run_id),
            events=[
                stored_protocol_event(
                    run_id=str(parent_run_id),
                    thread_id=str(conversation.id),
                    seq=1,
                    method="input.requested",
                    namespace=["subgraph:worker"],
                    data={"interrupt_id": "intr-1", "payload": {"question": "approve?"}},
                )
            ],
            status="completed",
        )
    )
    await db.commit()

    async def fail_start_conversation_run(**_kwargs):
        raise AssertionError("stale namespace must reject before worker start")

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fail_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "resume-stale-ns",
            "method": "input.respond",
            "params": {
                "namespace": ["wrong"],
                "interrupt_id": "intr-1",
                "response": {"decisions": [{"type": "approve"}]},
            },
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "type": "error",
        "id": "resume-stale-ns",
        "error": {
            "code": "STALE_INTERRUPT",
            "message": "input.respond namespace does not match the pending interrupt",
        },
    }
    resume_rows = await db.scalars(
        select(ConversationRun).where(
            ConversationRun.conversation_id == conversation.id,
            ConversationRun.source == "resume",
        )
    )
    assert list(resume_rows) == []


@pytest.mark.asyncio
async def test_input_respond_command_rejects_unknown_batched_interrupt(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    parent_run_id = uuid.uuid4()
    db.add(
        ConversationRun(
            id=parent_run_id,
            conversation_id=conversation.id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            source="chat",
            status="interrupted",
            is_active=False,
            interrupt_id="intr-a",
        )
    )
    db.add(
        MessageEvent(
            conversation_id=conversation.id,
            assistant_msg_id=str(parent_run_id),
            events=[
                stored_protocol_event(
                    run_id=str(parent_run_id),
                    thread_id=str(conversation.id),
                    seq=1,
                    method="input.requested",
                    namespace=["root"],
                    data={"interrupt_id": "intr-a", "payload": {"question": "A"}},
                )
            ],
            status="completed",
        )
    )
    await db.commit()

    async def fail_start_conversation_run(**_kwargs):
        raise AssertionError("unknown interrupt must reject before worker start")

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fail_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "resume-unknown",
            "method": "input.respond",
            "params": {
                "responses": [
                    {
                        "namespace": ["root"],
                        "interrupt_id": "intr-a",
                        "response": {"decisions": [{"type": "approve"}]},
                    },
                    {
                        "namespace": ["subgraph:worker"],
                        "interrupt_id": "intr-b",
                        "response": {"decisions": [{"type": "reject"}]},
                    },
                ]
            },
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "type": "error",
        "id": "resume-unknown",
        "error": {
            "code": "STALE_INTERRUPT",
            "message": "input.respond interrupt_id is not pending",
        },
    }
    resume_rows = await db.scalars(
        select(ConversationRun).where(
            ConversationRun.conversation_id == conversation.id,
            ConversationRun.source == "resume",
        )
    )
    assert list(resume_rows) == []


@pytest.mark.asyncio
async def test_run_start_command_accepts_sdk_camel_case_enqueue_strategy(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)

    async def fake_dispatch(_conversation_id: uuid.UUID):
        return None

    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.dispatch_next_for_conversation",
        fake_dispatch,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "run-enqueue",
            "method": "run.start",
            "params": {
                "input": {"messages": [{"role": "user", "content": "hi"}]},
                "multitaskStrategy": "enqueue",
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["result"]["multitask_strategy"] == "enqueue"
    assert response.json()["result"]["input_status"] == "pending"
    assert "input_id" in response.json()["result"]
    assert "run_id" not in response.json()["result"]


@pytest.mark.asyncio
async def test_run_start_command_persists_direct_input_for_failed_run_retry(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    submitted_input = {"messages": [{"role": "user", "content": "retry this exact input"}]}

    async def fake_start_conversation_run(**_kwargs):
        return None

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "direct-accepted",
            "method": "run.start",
            "params": {
                "client_request_id": "direct-request",
                "input": submitted_input,
            },
        },
    )

    assert response.status_code == 200
    run_id = uuid.UUID(response.json()["result"]["run_id"])
    persisted = (
        await db.execute(
            select(ConversationRunInput).where(
                ConversationRunInput.client_request_id == "direct-request"
            )
        )
    ).scalar_one()
    assert persisted.run_id == run_id
    assert persisted.status == "claimed"
    assert persisted.input_payload == submitted_input

    recovered_payloads = []

    async def fake_recovery_start(**kwargs):
        recovered_payloads.append(kwargs["input_payload"])

    monkeypatch.setattr(
        conversation_run_queue_worker,
        "start_conversation_run",
        fake_recovery_start,
    )
    assert await conversation_run_queue_worker.recover_conversation_queue() == 1
    assert recovered_payloads == [submitted_input]

    run = await db.get(ConversationRun, run_id, with_for_update=True)
    assert run is not None
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="test")
    await conversation_run_service.transition_run(db, run, "failed", error_code="stream_error")
    await db.commit()

    listed = await client.get(f"/api/conversations/{conversation.id}/run-inputs")
    assert listed.status_code == 200
    item = next(item for item in listed.json()["items"] if item["run_id"] == str(run_id))
    assert item["status"] == "claimed"
    assert item["input_payload"] == submitted_input

    endpoint = f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands"
    later = await client.post(
        endpoint,
        json={
            "id": "direct-accepted",
            "method": "run.start",
            "params": {"input": {"messages": [{"role": "user", "content": "later"}]}},
        },
    )
    later_run_id = uuid.UUID(later.json()["result"]["run_id"])
    later_input = await db.scalar(
        select(ConversationRunInput).where(ConversationRunInput.run_id == later_run_id)
    )
    assert later.status_code == 200
    assert later_input is not None
    assert later_input.client_request_id not in {"direct-accepted", "direct-request"}


@pytest.mark.asyncio
async def test_run_start_command_rejects_reused_explicit_direct_input_identity(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)

    async def fake_start_conversation_run(**_kwargs):
        return None

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )
    endpoint = f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands"
    params = {
        "client_request_id": "stable-direct-request",
        "input": {"messages": [{"role": "user", "content": "first"}]},
    }

    first = await client.post(
        endpoint,
        json={"id": "first", "method": "run.start", "params": params},
    )
    first_run = await db.get(
        ConversationRun,
        uuid.UUID(first.json()["result"]["run_id"]),
        with_for_update=True,
    )
    assert first_run is not None
    await conversation_run_service.transition_run(
        db,
        first_run,
        "running",
        worker_instance_id="test",
    )
    await conversation_run_service.transition_run(db, first_run, "completed")
    await db.commit()

    replay = await client.post(
        endpoint,
        json={"id": "replay", "method": "run.start", "params": params},
    )

    assert replay.status_code == 200
    assert replay.json()["error"] == {
        "code": "MULTITASK_REJECTED",
        "message": "Client request id was already used for a conversation input",
    }
    runs = list(
        (
            await db.execute(
                select(ConversationRun).where(ConversationRun.conversation_id == conversation.id)
            )
        ).scalars()
    )
    assert runs == [first_run]


@pytest.mark.asyncio
async def test_run_start_command_promotes_draft_conversation_to_ui(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    conversation.source = "draft"
    conversation.title = "새 대화"
    await db.commit()
    started = {}

    async def fake_start_conversation_run(**kwargs):
        started.update(kwargs)

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "run-draft",
            "method": "run.start",
            "params": {
                "input": {"messages": [{"role": "user", "content": "draft hello"}]},
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["type"] == "success"
    await db.refresh(conversation)
    assert conversation.source == "ui"
    assert conversation.title == "draft hello"
    assert started["conversation_id"] == conversation.id


@pytest.mark.asyncio
async def test_run_start_command_forwards_edit_source_to_worker(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    started = {}

    async def fake_fork_overwrite_input(**kwargs):
        assert kwargs["checkpoint_id"] == "ck-before-user"
        assert [message.content for message in kwargs["append_messages"]] == ["edited prompt"]
        return {"messages": [{"role": "user", "content": "edited prompt"}]}

    async def fake_start_conversation_run(**kwargs):
        started.update(kwargs)

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol_commands._fork_overwrite_input",
        fake_fork_overwrite_input,
    )
    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "run-edit",
            "method": "run.start",
            "params": {
                "checkpoint": {"checkpoint_id": "ck-before-user"},
                "input": {"messages": [{"role": "user", "content": "edited prompt"}]},
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["type"] == "success"
    assert started["moldy_source"] == "edit"
    run = await db.get(ConversationRun, uuid.UUID(response.json()["result"]["run_id"]))
    assert run is not None
    assert run.source == "edit"
    persisted = await db.scalar(
        select(ConversationRunInput).where(ConversationRunInput.run_id == run.id)
    )
    assert persisted is None


@pytest.mark.asyncio
async def test_run_start_command_strips_trailing_assistant_for_regenerate(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conversation = await _seed_protocol_conversation(db)
    fork_kwargs = {}
    started = {}

    async def fake_fork_overwrite_input(**kwargs):
        fork_kwargs.update(kwargs)
        return {"messages": []}

    async def fake_start_conversation_run(**kwargs):
        started.update(kwargs)

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol_commands._fork_overwrite_input",
        fake_fork_overwrite_input,
    )
    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "run-regenerate",
            "method": "run.start",
            "params": {
                "checkpoint": {"checkpoint_id": "ck-leaf-with-assistant"},
                "input": {},
            },
        },
    )

    assert response.status_code == 200
    assert response.json()["type"] == "success"
    assert fork_kwargs["drop_trailing_assistant"] is True
    assert started["moldy_source"] == "regenerate"
    run = await db.get(ConversationRun, uuid.UUID(response.json()["result"]["run_id"]))
    assert run is not None
    assert run.source == "regenerate"


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["interrupted", "replaced", "revoked"])
async def test_input_respond_waits_for_parent_run_interrupt_transition(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    outcome: str,
) -> None:
    """M8-2 regression: 인터럽트 승인 카드는 스트림 도중 이미 렌더되지만 부모
    run의 "interrupted" 전이 커밋은 워커 finalize 단계라, 전이 전에 도착한
    resume은 즉시 RESUME_NOT_FOUND로 튕겼다. 핸들러는 활성 run이 전이를 마칠
    때까지 짧게 기다렸다가 성공해야 한다."""

    conversation = await _seed_protocol_conversation(db)
    parent_run = ConversationRun(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        user_id=TEST_USER_ID,
        source="chat",
        status="running",
        is_active=True,
    )
    db.add(parent_run)
    await db.commit()
    run_id = parent_run.id

    original_status = conversation_run_service.resume_candidate_status
    observations: list[uuid.UUID | None] = []

    async def transition_before_third_lookup(
        session: AsyncSession,
        target: Conversation,
        context: OrgContext,
        *,
        run_id: uuid.UUID | None = None,
    ) -> tuple[uuid.UUID, str] | None:
        assert live_proof(session) is None
        observations.append(run_id)
        if len(observations) == 3:
            run = await session.get(ConversationRun, run_id)
            assert run is not None
            run.status = "completed" if outcome == "replaced" else "interrupted"
            run.is_active = False
            run.interrupt_id = "intr-wait"
            if outcome == "replaced":
                # A new parent can have the same tool/input ID. This click names the old one.
                session.add(
                    ConversationRun(
                        conversation_id=target.id,
                        agent_id=target.agent_id,
                        user_id=context.user_id,
                        source="chat",
                        status="interrupted",
                        is_active=False,
                        interrupt_id="intr-wait",
                    )
                )
            if outcome == "revoked":
                actor = await session.get(User, context.user_id)
                assert actor is not None
                actor.is_active = False
            await session.commit()
        return await original_status(session, target, context, run_id=run_id)

    monkeypatch.setattr(
        conversation_run_service, "resume_candidate_status", transition_before_third_lookup
    )

    started = {}

    async def fake_start_conversation_run(**kwargs):
        started.update(kwargs)

    monkeypatch.setattr(
        "app.routers.conversation_agent_protocol.start_conversation_run",
        fake_start_conversation_run,
    )

    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "resume-wait-1",
            "method": "input.respond",
            "params": {
                "namespace": [],
                "interrupt_id": "intr-wait",
                "response": {"decisions": [{"type": "approve"}]},
            },
        },
    )

    assert observations == [None, run_id, run_id]
    if outcome == "revoked":
        assert response.status_code == 404
        assert not started
        return
    assert response.status_code == 200
    if outcome == "replaced":
        assert response.json()["error"]["code"] == "RESUME_NOT_FOUND"
        assert not started
        return
    payload = response.json()
    assert payload["type"] == "success", payload
    assert started["moldy_source"] == "resume"
    accepted = await db.get(ConversationRun, started["run_id"])
    assert accepted is not None and accepted.parent_run_id == run_id


@pytest.mark.asyncio
async def test_input_respond_fails_fast_without_any_run(
    client: AsyncClient,
    db: AsyncSession,
) -> None:
    """대조군: 활성 run도 인터럽트 run도 없으면(진짜 not-found) 대기 없이 즉시
    RESUME_NOT_FOUND — bounded wait가 사용자 오류 경로에 지연을 더하면 안 된다."""

    conversation = await _seed_protocol_conversation(db)

    begun = time.monotonic()
    response = await client.post(
        f"/api/conversations/{conversation.id}/langgraph/threads/{conversation.id}/commands",
        json={
            "id": "resume-none-1",
            "method": "input.respond",
            "params": {
                "namespace": [],
                "interrupt_id": "intr-none",
                "response": {"decisions": [{"type": "approve"}]},
            },
        },
    )
    elapsed = time.monotonic() - begun

    assert response.status_code == 200
    payload = response.json()
    assert payload["type"] == "error"
    assert payload["error"]["code"] == "RESUME_NOT_FOUND"
    assert elapsed < 1.0, elapsed
