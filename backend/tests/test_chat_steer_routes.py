import json
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import require_conversation_agent_id
from app.config import settings
from app.dependencies import CurrentUser
from app.feature_settings import CHAT_STEER
from app.models.conversation import Conversation
from app.models.organization import Organization, Tenant
from app.schemas.conversation_scope import ConversationPolicyTarget
from app.services import conversation_run_service, conversation_stream_service
from app.services.conversation_run_steers import CONVERSATION_STEERS
from app.services.conversation_runtime_policy import ensure_conversation_runtime_policy
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID, register_session
from tests.feature_setting_helpers import company_default_on
from tests.integration._seed import seed_conversation_with_agent


@pytest.fixture
def enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    company_default_on(monkeypatch)


async def active_run(db: AsyncSession) -> tuple[UUID, UUID]:
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get(Conversation, conversation_id)
    assert conversation is not None
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=require_conversation_agent_id(conversation),
        context=unit_context(TEST_USER_ID),
        source="chat",
        input_preview="inspect the sources",
    )
    await conversation_run_service.transition_run(db, run, "running", worker_instance_id="worker")
    await db.commit()
    return conversation_id, run.id


def steer_envelope(
    conversation_id: UUID, run_id: UUID, *, key: UUID | None = None, **values: Any
) -> dict[str, Any]:
    request_id = str(key or uuid4())
    return {
        "threadId": str(conversation_id),
        "runId": f"mctl1:steer:{request_id}",
        "protocolVersion": "1.0",
        "messages": [],
        "tools": [],
        "state": {},
        "context": [],
        "forwardedProps": {
            "moldy": {
                "operation": "steer",
                "targetRunId": str(run_id),
                "requestId": request_id,
                "text": "include more sources",
                **values,
            }
        },
    }


def _frames(response: Response) -> list[dict[str, Any]]:
    return [
        json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")
    ]


def steer_receipt(response: Response) -> dict[str, Any]:
    return _frames(response)[1]["value"]["receipt"]


@pytest.mark.usefixtures("enabled")
async def test_receipt_replays_after_disconnect_disable_and_retry(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    conversation_id, run_id = await active_run(db)
    root = f"/api/conversations/{conversation_id}"
    path = f"{root}/ag-ui/runs"
    instruction = "국내 사례만 조사해 줘"
    request = steer_envelope(conversation_id, run_id, text=instruction)
    first = await client.post(path, json=request)
    assert first.status_code == 200, first.text
    receipt = steer_receipt(first)
    assert receipt["run_id"] == str(run_id) and receipt["status"] == "pending"
    assert receipt["text"] == instruction and receipt["applied_at"] is None
    assert steer_receipt(await client.post(path, json=request)) == receipt
    assert (await client.get(f"{root}/runs/{run_id}/steers")).json() == [receipt]

    monkeypatch.setattr(settings, "chat_steer_enabled", False)
    assert (
        await client.post(path, json=steer_envelope(conversation_id, run_id))
    ).status_code == 404
    recovered = await client.get(f"/api/conversations/{conversation_id}/steers")
    assert recovered.json() == [receipt]
    active = await conversation_run_service.get_active_run(
        db, conversation_id=conversation_id, context=unit_context(TEST_USER_ID)
    )
    assert active is not None and active.id == run_id and active.cancel_requested_at is None


@pytest.mark.usefixtures("enabled")
async def test_steer_refuses_a_run_from_another_conversation(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id, _ = await active_run(db)
    _, other_run_id = await active_run(db)
    root = f"/api/conversations/{conversation_id}"
    missing = uuid4()
    for existing, absent in (
        (
            await client.get(f"{root}/runs/{other_run_id}/steers"),
            await client.get(f"{root}/runs/{missing}/steers"),
        ),
        (
            await client.post(
                f"{root}/ag-ui/runs", json=steer_envelope(conversation_id, other_run_id)
            ),
            await client.post(f"{root}/ag-ui/runs", json=steer_envelope(conversation_id, missing)),
        ),
    ):
        assert existing.status_code == absent.status_code == 404
        assert existing.json() == absent.json()
    assert (await client.get(f"/api/conversations/{conversation_id}/steers")).json() == []


@pytest.mark.usefixtures("enabled")
async def test_ag_ui_steer_emits_and_persists_the_same_receipt(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id, run_id = await active_run(db)
    base = f"/api/conversations/{conversation_id}"
    text = "Include the domestic examples."
    envelope = steer_envelope(conversation_id, run_id, text=text, queueIfCompleted=False)
    response = await client.post(f"{base}/ag-ui/runs", json=envelope)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"].startswith("text/event-stream")
    frames = _frames(response)
    assert [event["type"] for event in frames] == ["RUN_STARTED", "CUSTOM", "RUN_FINISHED"]
    assert frames[0]["runId"] == frames[2]["runId"] == envelope["runId"]
    assert frames[1]["name"] == "moldy.command_receipt"
    receipt = frames[1]["value"]["receipt"]
    assert receipt["text"] == text and receipt["status"] == "pending"

    envelope["forwardedProps"]["moldy"]["queueIfCompleted"] = True
    conflict = await client.post(f"{base}/ag-ui/runs", json=envelope)
    assert conflict.status_code == 409
    assert (await client.get(f"{base}/steers")).json() == [receipt]
    active = await client.get(f"{base}/runs/active")
    assert active.json()["id"] == str(run_id)


@pytest.mark.usefixtures("enabled")
async def test_steer_input_contract_limits_content_and_ids(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id, run_id = await active_run(db)
    root = f"/api/conversations/{conversation_id}"
    invalid_controls: list[dict[str, Any]] = [
        {"text": "  "},
        {"text": "x" * 12_001},
        {"requestId": "not-a-uuid"},
        {"attachmentIds": ["file"]},
    ]
    for controls in invalid_controls:
        response = await client.post(
            f"{root}/ag-ui/runs", json=steer_envelope(conversation_id, run_id, **controls)
        )
        assert response.status_code == 422, response.text
    assert (await client.get(f"{root}/runs/{run_id}/steers")).json() == []


@pytest.mark.usefixtures("enabled")
async def test_steer_requires_authenticated_actor_and_csrf(raw_client: AsyncClient) -> None:
    conversation_id, run_id = uuid4(), uuid4()
    path = f"/api/conversations/{conversation_id}/ag-ui/runs"
    payload = steer_envelope(conversation_id, run_id)
    assert (await raw_client.post(path, json=payload)).status_code == 401
    session = await register_session(raw_client, email="steer-auth@test.com", name="Steer Test")
    session.apply(raw_client)
    assert (await raw_client.post(path, json=payload)).status_code == 403
    assert (await raw_client.post(path, headers=session.headers(), json=payload)).status_code == 404


async def _allow(db: AsyncSession, *, company: bool | None, organization: bool | None) -> None:
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    org = await db.get(Organization, TEST_ORG_ID)
    assert tenant is not None and org is not None
    tenant.settings = {} if company is None else {"features": {CHAT_STEER: company}}
    org.settings = {} if organization is None else {"features": {CHAT_STEER: organization}}
    await db.commit()


async def test_an_instruction_is_taken_only_where_the_feature_is_on(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    await seed_conversation_with_agent()
    await _allow(db, company=False, organization=None)
    conversation_id, run_id = await active_run(db)

    async def send() -> Response:
        return await client.post(
            f"/api/conversations/{conversation_id}/ag-ui/runs",
            json=steer_envelope(conversation_id, run_id, text="국내 사례만"),
        )

    assert (await send()).status_code == 404
    await _allow(db, company=True, organization=None)
    denied = await send()
    assert denied.status_code == 409 and "STEER_RUN_INACTIVE" in denied.text
    active = await client.get(f"/api/conversations/{conversation_id}/runs/active")
    assert active.json()["steer_enabled"] is False
    conversation_id, run_id = await active_run(db)
    assert (await send()).status_code == 200
    await _allow(db, company=True, organization=False)
    assert (await send()).status_code == 404
    await _allow(db, company=True, organization=True)
    monkeypatch.setattr(settings, "chat_steer_enabled", False)
    assert (await send()).status_code == 404


async def test_a_run_is_built_to_take_instructions_only_where_the_feature_is_on(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "chat_steer_enabled", True)
    monkeypatch.setattr(settings, "inbox_agent_sources_enabled", False)
    conversation_id = await seed_conversation_with_agent()
    context = unit_context(TEST_USER_ID)
    await ensure_conversation_runtime_policy(db, ConversationPolicyTarget(conversation_id, context))
    await db.commit()
    monkeypatch.setattr(
        conversation_stream_service,
        "resolve_llm_api_key_for_agent",
        AsyncMock(return_value="sk-test"),
    )
    user = CurrentUser(id=TEST_USER_ID, email="test@test.com", name="T")

    async def store() -> object:
        cfg = await conversation_stream_service.resolve_agent_context(
            db, conversation_id, user, context=context
        )
        return cfg.steer_store

    assert await store() is CONVERSATION_STEERS
    await _allow(db, company=False, organization=None)
    assert await store() is None
    await _allow(db, company=True, organization=None)
    assert await store() is CONVERSATION_STEERS
    await _allow(db, company=True, organization=False)
    assert await store() is None


@pytest.mark.usefixtures("enabled")
async def test_apply_queued_item_is_atomic_and_replayable(
    client: AsyncClient, db: AsyncSession
) -> None:
    from app.services import conversation_run_queue_service

    conversation_id, run_id = await active_run(db)
    root = f"/api/conversations/{conversation_id}"
    item = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=unit_context(TEST_USER_ID),
        client_request_id="queue-first",
        source="chat",
        input_payload={
            "messages": [
                {
                    "role": "user",
                    "metadata": {},
                    "content": [{"type": "text", "text": "include sources"}],
                }
            ]
        },
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    path = f"{root}/run-inputs/{item.id}/promote"
    request = {"expected_revision": 1, "target_run_id": str(run_id)}
    assert (await client.post(path, json={**request, "expected_revision": 2})).status_code == 409
    assert (await client.get(f"{root}/steers")).json() == []
    first = await client.post(path, json=request)
    assert first.status_code == 200, first.text
    assert first.json()["status"] == "canceled"
    assert (await client.post(path, json=request)).json() == first.json()
    receipts = (await client.get(f"{root}/steers")).json()
    assert [(r["run_id"], r["text"], r["status"]) for r in receipts] == [
        (str(run_id), "include sources", "pending")
    ]
    active = (await client.get(f"{root}/runs/active")).json()
    assert active["id"] == str(run_id) and not active["cancel_requested_at"]


@pytest.mark.usefixtures("enabled")
@pytest.mark.parametrize(("enabled_attachments", "status"), [(False, 409), (True, 404)])
async def test_apply_queued_attachment_keeps_input_and_run(
    client: AsyncClient,
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    enabled_attachments: bool,
    status: int,
) -> None:
    from app.services import conversation_run_queue_service

    monkeypatch.setattr(settings, "chat_steer_attachments_enabled", enabled_attachments)
    conversation_id, run_id = await active_run(db)
    item = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=unit_context(TEST_USER_ID),
        client_request_id="attached",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "review this file"}]},
        attachment_ids=[uuid4()],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    path = f"/api/conversations/{conversation_id}/run-inputs/{item.id}/promote"
    result = await client.post(path, json={"expected_revision": 1, "target_run_id": str(run_id)})
    assert result.status_code == status
    if not enabled_attachments:
        assert "STEER_ATTACHMENTS_DISABLED" in result.text
    await db.refresh(item)
    assert item.status == "pending" and item.revision == 1
    assert (await client.get(f"/api/conversations/{conversation_id}/steers")).json() == []


@pytest.mark.usefixtures("enabled")
async def test_apply_racing_completion_becomes_one_followup(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.models.conversation_run import ConversationRun

    conversation_id, run_id = await active_run(db)
    run = await db.get(ConversationRun, run_id)
    assert run is not None
    await conversation_run_service.transition_run(db, run, "completed")
    await db.commit()
    dispatch = AsyncMock()
    monkeypatch.setattr(
        "app.services.conversation_run_queue_worker.dispatch_next_for_conversation", dispatch
    )
    path = f"/api/conversations/{conversation_id}/ag-ui/runs"
    data = steer_envelope(conversation_id, run_id, text="one more", queueIfCompleted=True)
    result = await client.post(path, json=data)
    assert result.status_code == 200, result.text
    receipt = steer_receipt(result)
    assert receipt["status"] == "queued"
    assert steer_receipt(await client.post(path, json=data)) == receipt
    queue = (await client.get(f"/api/conversations/{conversation_id}/run-inputs")).json()["items"]
    assert len(queue) == 1 and queue[0]["id"] == receipt["queued_input_id"]
    dispatch.assert_awaited_with(conversation_id)
