"""Only Moldy can allocate a managed chat. Its existing separate chat remains usable."""

from unittest.mock import AsyncMock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import legacy_service
from app.feature_settings import MOLDY_MAIN, with_feature
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.moldy import MoldyProfile
from app.models.organization import Organization
from app.models.spend_event import SpendEvent
from app.models.token_usage import TokenUsage
from app.models.web_change_receipt import WebChangeReceipt
from app.services import moldy_private
from app.services.chat.chat_execution_preparation import create_conversation
from app.services.moldy_private_turn import prepare_profile
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_command_http import _body, _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_private import login as login
from tests.test_moldy_sessions import SESSIONS
from tests.test_moldy_sessions import configured as configured


async def _disable(db) -> None:
    org = await db.get_one(Organization, TEST_ORG_ID)
    org.settings = with_feature(org.settings, MOLDY_MAIN, False)
    await db.commit()


def _send(conversation_id: UUID) -> dict:
    data = _body(conversation_id)
    data["forwardedProps"] = {"moldy": {"operation": "send", "strategy": "enqueue"}}
    return data


@pytest.mark.parametrize("enabled", [True, False])
async def test_private_only_profile_cannot_be_used_as_a_standard_agent(
    db, client, configured, login, enabled, detached_reader, monkeypatch
) -> None:
    ctx = unit_context(TEST_USER_ID)
    await moldy_private.start(db, ctx, login, configured, legacy_service())
    await prepare_profile(db, ctx, legacy_service(), configured)
    profile = (await db.scalars(select(MoldyProfile))).one()
    assert not profile.main_conversation_id
    agent_id = profile.agent_id
    if not enabled:
        await _disable(db)
    path = f"/api/agents/{agent_id}"
    assert (await client.get(path)).status_code == 404
    for suffix in ["", "/draft"]:
        response = await client.post(path + "/conversations" + suffix, json={})
        assert response.status_code == 404
    assert not await db.scalar(select(func.count()).select_from(Conversation))

    existing = await create_conversation(db, agent_id, context=ctx)
    await db.commit()
    before = await effects(db)
    wake = AsyncMock()
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", wake)
    denied = await client.post(_endpoint(existing.id), json=_send(existing.id))
    assert denied.status_code == 404
    assert before == await effects(db)
    wake.assert_not_awaited()


@pytest.mark.parametrize("enabled", [True, False])
async def test_separate_conversation_preserves_its_origin_and_current_permission(
    db, client, configured, enabled, detached_reader, monkeypatch
) -> None:
    data = {"request_id": str(uuid4()), "mode": "separate", "intent": "send"}
    enrolled = (await client.post(SESSIONS, json=data)).json()
    agent_id, cid = enrolled["agent_id"], UUID(enrolled["conversation_id"])
    path = f"/api/agents/{agent_id}"
    if not enabled:
        await _disable(db)
    detail = await client.get(path)
    if enabled:
        assert detail.status_code == 200
        assert detail.json()["view"] == "runner"
        assert detail.json()["my_permissions"] == ["can_run"]
        assert not {"system_prompt", "llm_credential_id"}.intersection(detail.json())
    else:
        assert detail.status_code == 404
    before = await effects(db)
    wake = AsyncMock()
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", wake)
    result = await client.post(_endpoint(cid), json=_send(cid))
    if enabled:
        assert result.status_code == 200
        assert (await effects(db))["conversation_run_inputs"] == before[
            "conversation_run_inputs"
        ] + 1
        wake.assert_awaited_once()
    else:
        assert result.status_code == 404
        assert before == await effects(db)
        wake.assert_not_awaited()


async def effects(db: AsyncSession) -> dict[str, int]:
    return {
        model.__tablename__: int(await db.scalar(select(func.count()).select_from(model)) or 0)
        for model in (
            ConversationRun,
            ConversationRunInput,
            ConversationRunSteer,
            WebChangeReceipt,
            AgUiCommandReceipt,
            SpendEvent,
            TokenUsage,
        )
    }
