"""Owner-facing queue responses apply the reader's current policy to older input."""

import json
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Tenant
from app.schemas.conversation_gate import (
    SETTINGS_KEY,
    WEB_PUBLISHED_KEY,
    ConversationGateConfig,
    DetectionAction,
)
from app.services import conversation_run_queue_service
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.integration._seed import seed_conversation_with_agent


@pytest.mark.parametrize("action", ["redact", "block"])
async def test_legacy_queue_read_and_cancel_hide_unsafe_fields(
    client: AsyncClient, db: AsyncSession, action: DetectionAction
) -> None:
    conversation_id = await seed_conversation_with_agent()
    email = "queue.fixture@example.com"
    queued = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=unit_context(TEST_USER_ID),
        client_request_id=email,
        source="chat",
        input_payload={
            "messages": [
                {
                    "role": "user",
                    "id": email,
                    "content": [
                        {"type": "text", "text": "contact queue.fixture@"},
                        {"type": "text", "text": "example.com"},
                    ],
                    "metadata": {"arbitrary": email},
                }
            ],
            "other": email,
        },
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    await db.commit()
    url = f"/api/conversations/{conversation_id}/run-inputs"
    absent = await client.get(url, params={"input_id": str(uuid4())})
    assert absent.status_code == 200
    assert absent.json()["items"] == []
    before = await client.get(url, params={"input_id": str(queued.id)})
    assert before.status_code == 200
    assert email in before.text
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: ConversationGateConfig(
            web_mode="enforce", on_detection=action, prohibit_original=True
        ).model_dump(mode="json"),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()

    listed = await client.get(url)
    assert listed.status_code == 200, listed.text
    assert listed.headers["cache-control"] == "no-store"
    inbox = await client.get(f"/api/conversations/{conversation_id}/inbox")
    assert inbox.status_code == 200, inbox.text
    assert inbox.headers["cache-control"] == "no-store"
    assert inbox.json()[0]["id"] == str(queued.id)
    assert "queue.fixture" not in inbox.text and "example.com" not in inbox.text
    if action == "block":
        assert inbox.json()[0]["text"] is None
    else:
        assert inbox.json()[0]["text"].startswith("contact ")
    canceled = await client.delete(f"{url}/{queued.id}", params={"expected_revision": 1})
    assert canceled.status_code == 200, canceled.text
    for row in [listed.json()["items"][0], canceled.json()]:
        assert email not in json.dumps(row)
        assert row["id"] == row["client_request_id"] == str(queued.id)
        if action == "block":
            assert row["input_payload"] == {}
        else:
            (message,) = row["input_payload"]["messages"]
            assert message["content"].startswith("contact ")
            assert message.keys() == {"role", "content"}
        assert row["resource_context"] == []
    assert canceled.json()["status"] == "canceled"
    await db.refresh(queued)
    assert queued.input_payload["other"] == email  # disclosure is a read projection


async def test_legacy_queue_read_fails_closed_when_detector_is_unavailable(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id = await seed_conversation_with_agent()
    email = "queue.failure@example.com"
    await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=unit_context(TEST_USER_ID),
        client_request_id="historical",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": email}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: ConversationGateConfig(
            web_mode="enforce", required_detector="kr_model"
        ).model_dump(mode="json"),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()
    response = await client.get(f"/api/conversations/{conversation_id}/run-inputs")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "CONVERSATION_GATE_DETECTOR_UNAVAILABLE"
    assert email not in response.text


async def test_queue_policy_publication_during_inspection_discards_stale_projection(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.conversation_gate.policy import Direction, GatePolicy
    from app.services import conversation_gate_queue_display as display

    conversation_id = await seed_conversation_with_agent()
    email = "queue.recheck@example.com"
    await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=unit_context(TEST_USER_ID),
        client_request_id="before-change",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": email}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=0,
    )
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {
        **(tenant.settings or {}),
        WEB_PUBLISHED_KEY: True,
        SETTINGS_KEY: ConversationGateConfig(web_mode="observe").model_dump(mode="json"),
    }
    await db.commit()
    original = display.inspect_text

    async def inspect_then_publish(
        policy: GatePolicy, text: str, *, direction: Direction, identifier: bool = False
    ) -> str:
        visible = await original(policy, text, direction=direction, identifier=identifier)
        if text == email:
            tenant.settings = {
                **(tenant.settings or {}),
                SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(mode="json"),
            }
            await db.commit()
        return visible

    monkeypatch.setattr(display, "inspect_text", inspect_then_publish)
    response = await client.get(f"/api/conversations/{conversation_id}/run-inputs")
    assert response.status_code == 503
    assert response.json()["error"]["code"] == "CONVERSATION_GATE_STALE_POLICY"
    assert email not in response.text


async def test_accepted_turn_lookup_only_projects_the_requested_scoped_input(
    client: AsyncClient, db: AsyncSession
) -> None:
    conversation_id = await seed_conversation_with_agent()
    other_conversation_id = await seed_conversation_with_agent()
    ids = []
    for conversation, label in (
        (conversation_id, "older"),
        (conversation_id, "accepted"),
        (other_conversation_id, "separate"),
    ):
        queued = await conversation_run_queue_service.enqueue_input(
            db,
            conversation_id=conversation,
            context=unit_context(TEST_USER_ID),
            client_request_id=label,
            source="chat",
            input_payload={"messages": [{"role": "user", "content": label}]},
            attachment_ids=[],
            checkpoint_id=None,
            priority=0,
        )
        ids.append(queued.id)
        await db.commit()
    url = f"/api/conversations/{conversation_id}/run-inputs"
    selected = await client.get(url, params={"input_id": str(ids[1])})
    assert selected.status_code == 200
    assert [row["client_request_id"] for row in selected.json()["items"]] == ["accepted"]
    cross_conversation = await client.get(url, params={"input_id": str(ids[2])})
    assert cross_conversation.status_code == 200
    assert cross_conversation.json()["items"] == []
