"""Compatibility with clients that signal temporary chat on the regular endpoint."""

from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from tests.integration._seed import seed_conversation_with_agent
from tests.test_ag_ui_command_http import _body, _endpoint
from tests.test_ag_ui_command_http import detached_reader as detached_reader
from tests.test_moldy_admission import seed_main


@pytest.mark.parametrize(
    "controls",
    [
        {"mode": "private"},
        {"private": True},
        {"private_session_id": "private-tab-fixture"},
        {"privateSessionId": "private-tab-fixture"},
        {"secret": True},
        {"incognito": True},
        {"operation": "private"},
        {"runConfig": {"moldy": {"mode": "private"}}},
        {"runConfig": {"moldy": {"operation": "private"}}},
        {"runConfig": {"moldy": {"operation": "secret"}}},
        {"runConfig": {"moldy": {"operation": "incognito"}}},
    ],
)
@pytest.mark.parametrize("main", [False, True])
async def test_private_turn_does_not_fall_back_to_durable_chat(
    db, client, detached_reader, monkeypatch, main, controls
) -> None:
    wake = AsyncMock()
    monkeypatch.setattr("app.services.ag_ui_submission.wake_queued_start", wake)
    if main:
        ctx, body = await seed_main(db)
        cid = ctx.execution_conversation_id
    else:
        cid = await seed_conversation_with_agent()
        body = _body(cid)
        body["forwardedProps"] = {"moldy": {}}
    if "runConfig" in controls:
        body["forwardedProps"].update(controls)
    else:
        body["forwardedProps"]["moldy"].update({"operation": "send", **controls})
    marker = "private-marker-without-an-ordinary-turn"
    body["messages"][-1]["content"] = marker

    async def counts() -> list[int]:
        return [
            await db.scalar(select(func.count()).select_from(table))
            for table in (AgUiCommandReceipt, ConversationRunInput, ConversationRun)
        ]

    before = await counts()
    response = await client.post(_endpoint(cid), json=body)
    assert response.status_code == 422
    assert marker not in response.text and "private-tab-fixture" not in response.text
    assert await counts() == before
    assert not detached_reader
    wake.assert_not_called()
