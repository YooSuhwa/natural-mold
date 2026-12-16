"""Tool connection card, stage 1: a start-stage refusal that carries a connection
requirement reaches the browser as the refusal, with ``details.connection`` (1-A2).

The AG-UI submit path rolls the request back before it publishes the requirement. The
conversation row is expired by that rollback, so reading its agent afterwards must not
lazy-load (``MissingGreenlet`` turned every such refusal into a 500 without CORS headers,
and the card never appeared).
"""

from __future__ import annotations

from typing import Any

import pytest
from httpx import AsyncClient

from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import run_resolution
from app.services import ag_ui_submission
from tests.conftest import TEST_USER_ID
from tests.test_conversations_router import _seed_agent, _seed_conversation, _send_chat


def _my_missing_binding() -> dict[str, Any]:
    from uuid import uuid4

    return requirements.requirement(
        reason="missing",
        resource_type="mcp_server",
        resource_id=uuid4(),
        resource_name="Slack",
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="binding",
        tool_names=["post_message"],
        credential_id=None,
        definition_key="http_bearer",
    )


@pytest.mark.asyncio
async def test_a_start_refusal_with_a_requirement_answers_with_the_requirement(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    agent_id, _ = await _seed_agent()
    conversation_id = await _seed_conversation(agent_id)

    async def refused(**_: object) -> None:
        error = run_resolution.authorization_error(
            "credential_binding_required", {"resources": [{"type": "mcp_server"}]}
        )
        raise requirements.attach(error, [_my_missing_binding()])

    monkeypatch.setattr(ag_ui_submission, "accept_start", refused)
    response = await _send_chat(client, conversation_id, "이번 주 일정 정리해 줘")

    assert response.status_code == 409, response.text
    error = response.json()["error"]
    assert error["code"] == "credential_binding_required"
    [item] = error["details"]["connection"]["requirements"]
    assert item["resource"]["name"] == "Slack"
    assert item["connect"]["kind"] == "binding"
    assert "subject_user_id" not in item
