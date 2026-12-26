"""Archived diagnostic shapes are outside protected ordinary-turn disclosure."""

from datetime import UTC, datetime

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.models.conversation import Conversation
from app.models.message_event import MessageEvent
from app.models.organization import Tenant
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import trace_storage
from tests.authz.agent_execution_runtime_fixture import seed_runtime_run
from tests.authz.unit_scope_fixture import TEST_TENANT_ID


async def _publish(db: AsyncSession) -> None:
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: ConversationGateConfig(
            web_mode="enforce", prohibit_original=True
        ).model_dump(),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()


async def test_protected_chat_withholds_historical_diagnostics(
    client: AsyncClient, db: AsyncSession
) -> None:
    run, _, conv = await seed_runtime_run()
    marker = "trace-fixture@example.com"
    db.add(
        MessageEvent(
            conversation_id=conv.id,
            assistant_msg_id=str(run.id),
            events=[{"id": "event", "event": "message", "data": {"text": marker}}],
        )
    )
    await db.commit()
    base = f"/api/conversations/{conv.id}"
    original = await client.get(f"{base}/traces")
    assert original.status_code == 200 and marker in original.text
    assert original.headers["cache-control"] == "private, no-store"
    await _publish(db)
    traces = await client.get(f"{base}/traces")
    debug = await client.get(f"{base}/debug/traces")
    assert traces.status_code == 200 and traces.json() == []
    assert debug.status_code == 200 and debug.json()["traces"] == []
    for path in (f"debug/traces/{run.id}", "history-evidence/cp1"):
        denied = await client.get(f"{base}/{path}")
        assert denied.status_code == 404
        assert marker not in denied.text
    historical = await db.get(Conversation, conv.id)
    assert historical
    historical.agent_id = None
    historical.agent_lifecycle_state = "purged"
    historical.agent_purged_at = datetime.now(UTC)
    await db.commit()
    retained = await client.get(f"{base}/traces")
    assert retained.status_code == 200 and retained.json() == []


async def test_web_turn_header_never_discloses_events_or_linked_ids(
    client: AsyncClient, db: AsyncSession
) -> None:
    from app.conversation_gate.policy import GatePolicy
    from app.guardrails.pinning import ADMISSION_METADATA_KEY

    run, _, conv = await seed_runtime_run()
    await _publish(db)
    pin = GatePolicy(TEST_TENANT_ID, "enforce", surface="web_chat")
    run.metadata_json = {ADMISSION_METADATA_KEY: pin.to_snapshot()}
    db.add(run)
    marker = "trace-fixture@example.com"
    for ident in (str(run.id), marker):
        db.add(
            MessageEvent(
                conversation_id=conv.id,
                assistant_msg_id=ident,
                events=[{"id": "event", "event": "message", "data": {"text": marker}}],
                last_event_id=marker,
                linked_message_ids=[marker],
            )
        )
    await db.commit()
    response = await client.get(f"/api/conversations/{conv.id}/traces")
    assert response.status_code == 200 and marker not in response.text
    assert response.headers["cache-control"] == "private, no-store"
    [header] = response.json()
    assert header["assistant_msg_id"] == str(run.id)
    assert header["events"] == []
    assert header["last_event_id"] is header["linked_message_ids"] is None


async def test_discard_trace_list_when_policy_activates_during_read(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, _, conv = await seed_runtime_run()
    marker = "in-flight@example.com"
    db.add(
        MessageEvent(
            conversation_id=conv.id,
            assistant_msg_id=str(run.id),
            events=[{"id": "id", "event": "message", "data": {"text": marker}}],
        )
    )
    await db.commit()
    original = trace_storage.get_readable_conversation_traces

    async def publish_while_reading(
        session: AsyncSession, conversation: Conversation, context: OrgContext
    ) -> list[MessageEvent]:
        rows = await original(session, conversation, context)
        await _publish(db)
        return rows

    monkeypatch.setattr(trace_storage, "get_readable_conversation_traces", publish_while_reading)
    result = await client.get(f"/api/conversations/{conv.id}/traces")
    assert result.status_code == 409, result.text
    assert result.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"
    assert marker not in result.text


async def test_observation_changes_what_the_reader_sees_only_when_requested(
    client: AsyncClient, db: AsyncSession
) -> None:
    run, _, conv = await seed_runtime_run()
    marker = "visible-only-without-projection@example.invalid"
    db.add(
        MessageEvent(
            conversation_id=conv.id,
            assistant_msg_id=str(run.id),
            events=[{"id": "event", "event": "message", "data": {"text": marker}}],
        )
    )
    await db.commit()
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    for policy, visible in (
        (ConversationGateConfig(web_mode="off"), True),
        (ConversationGateConfig(web_mode="observe"), False),
        (ConversationGateConfig(web_mode="observe", display_restriction="none"), True),
        (ConversationGateConfig(web_mode="observe", display_restriction="protected"), False),
    ):
        tenant.settings = {
            **(tenant.settings or {}),
            SETTINGS_KEY: policy.model_dump(),
            WEB_PUBLISHED_KEY: policy.web_mode != "off",
        }
        await db.commit()
        traces = await client.get(f"/api/conversations/{conv.id}/traces")
        assert traces.status_code == 200, traces.text
        assert (marker in traces.text) is visible, policy
        assert traces.headers["cache-control"] == "private, no-store"
