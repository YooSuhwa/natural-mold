"""The authenticated history endpoints reproject old turns and recheck before returning."""

from __future__ import annotations

from typing import Any
from unittest.mock import AsyncMock

import pytest
from httpx import AsyncClient
from langchain_core.messages import AIMessage, HumanMessage
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_gate.policy import GatePolicy
from app.models.organization import Tenant
from app.routers import conversation_transcript
from app.schemas.conversation import MessagesEnvelope
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services import ag_ui_snapshot
from app.services.thread_branch_service import _CheckpointSlim
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.test_ag_ui_v1_read_recovery import _sign_in
from tests.test_conversation_run_message_links import _create_run, _seed_conversation
from tests.test_thread_branch import _FakeCheckpointer

pytestmark = pytest.mark.asyncio


async def test_historical_checkpoint_reprojected_across_web_read_endpoints(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, conversation = await _seed_conversation(db)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    policy = ConversationGateConfig(web_mode="enforce")
    tenant.settings = {
        **(tenant.settings or {}),
        SETTINGS_KEY: policy.model_dump(),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()
    _sign_in(raw_client)
    stem = "history-gate-fixture"
    user = HumanMessage(
        id="historical-user-message",
        content=[{"type": "text", "text": f"To {stem}@"}, {"type": "text", "text": "example.net"}],
    )
    assistant = AIMessage(id="historical-assistant-message", content="ordinary reply")
    # LangGraph UUIDv6 from a real browser turn: "397-719" crosses a UUID separator.
    checkpoint_id = "1f1ee397-719c-6f70-8000-0519d9e352e2"
    saver = _FakeCheckpointer([_CheckpointSlim(checkpoint_id, None, [user, assistant])])
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    url = f"/api/conversations/{conversation.id}"
    for path in (
        "/messages",
        "/messages?view=export",
        "/ag-ui/snapshot?display=true",
        "/ag-ui/history-page",
    ):
        response = await raw_client.get(url + path)
        assert response.status_code == 200, response.text
        assert stem not in response.text and "example.net" not in response.text
        assert "ordinary reply" in response.text and "[이메일]" in response.text
        assert response.headers["cache-control"] == "no-store"
        assert checkpoint_id in response.text
        if "/ag-ui/" in path:
            data = response.json()
            version = data.get("history", data)["outputPolicyVersion"]
            assert len(version) == 64


async def test_empty_snapshot_discards_response_if_policy_changes_during_assembly(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, conversation = await _seed_conversation(db)
    await db.commit()
    _sign_in(raw_client)
    old = None
    stronger = GatePolicy(TEST_TENANT_ID, "enforce")
    resolve = AsyncMock(side_effect=[old, stronger])
    monkeypatch.setattr(ag_ui_snapshot, "conversation_output_policy", resolve)
    monkeypatch.setattr(
        "app.agent_runtime.checkpointer.get_checkpointer", lambda: _FakeCheckpointer([])
    )
    response = await raw_client.get(f"/api/conversations/{conversation.id}/ag-ui/snapshot")
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"
    assert resolve.await_count == 2


@pytest.mark.parametrize("view", ["owner", "export"])
async def test_first_policy_publication_while_reading_legacy_history_requires_a_new_read(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, view: str
) -> None:
    _, conversation = await _seed_conversation(db)
    await db.commit()
    _sign_in(raw_client)
    monkeypatch.setattr(
        "app.agent_runtime.checkpointer.get_checkpointer", lambda: _FakeCheckpointer([])
    )
    read = conversation_transcript.read_transcript

    async def publish_during_read(session: AsyncSession, **kwargs: Any) -> MessagesEnvelope:
        result = await read(session, **kwargs)
        await session.execute(
            update(Tenant)
            .where(Tenant.id == TEST_TENANT_ID)
            .values(
                settings={
                    SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
                    WEB_PUBLISHED_KEY: True,
                },
            )
        )
        return result

    monkeypatch.setattr(conversation_transcript, "read_transcript", publish_during_read)
    response = await raw_client.get(
        f"/api/conversations/{conversation.id}/messages", params={"view": view}
    )
    assert response.status_code == 409
    assert response.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"


async def test_export_does_not_recover_an_unfinished_checkpoint_after_failure(
    raw_client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, conversation = await _seed_conversation(db)
    failed = await _create_run(db, conversation=conversation, agent=agent)
    failed.status, failed.is_active = "failed", False
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant
    tenant.settings = {
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(),
        WEB_PUBLISHED_KEY: True,
    }
    conversation.title = "Stored title opaque-credential-fixture"
    await db.commit()
    _sign_in(raw_client)
    saver = _FakeCheckpointer(
        [
            _CheckpointSlim(
                "head",
                None,
                [
                    HumanMessage(id="question", content="please continue"),
                    AIMessage(id="partial", content="unsealed-address@"),
                ],
            )
        ]
    )
    monkeypatch.setattr("app.agent_runtime.checkpointer.get_checkpointer", lambda: saver)
    monkeypatch.setattr(
        conversation_transcript,
        "collect_conversation_secret_values",
        AsyncMock(return_value={"opaque-credential-fixture"}),
    )
    result = await raw_client.get(
        f"/api/conversations/{conversation.id}/messages", params={"view": "export"}
    )
    assert result.status_code == 200, result.text
    assert result.json()["latest_run"] is None
    assert "unsealed-address" not in result.text and "opaque-credential-fixture" not in result.text
    assert [row["content"] for row in result.json()["messages"]] == ["please continue"]
