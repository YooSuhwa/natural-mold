"""The in-run card's interrupt items follow the card flag (rollout: 카드(1-1·1-2·1-4~1-6) |
tool_connection_card_enabled | 지금 동작).

With the card flag off an ``auth_required`` item is the item the previous release sent: no
``connection`` and no ``connect.scope``, so the client shows the previous card. With the
flag on, or while a wait is processed under ``card_semantics()``, it also carries the
connection requirement (1-6).
"""

from __future__ import annotations

from typing import Any

import pytest

from app.agent_runtime import checkpointer
from app.agent_runtime.ag_ui_v1_interrupt_payload import interrupt_fields
from app.config import settings
from app.credentials.connection_requirements import card_semantics
from app.models.conversation import Conversation
from app.services.ag_ui_snapshot import load_ag_ui_snapshot
from tests.test_ag_ui_pending_checkpoint import PausedChat
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_tool_connection_wait_check_p9 import _tool
from tests.test_tool_connection_wait_checkpoint_p15 import _auth, _pause

SERVER = "5d7c9a55-6a2e-4c43-9c0c-1f3f3f7f2a10"
TOOL = "0b3b1d0e-8e51-4d6c-9a43-2f0f6f1d7c21"


def _guard_payload() -> dict[str, Any]:
    """A bundled in-run payload as the connection guard asks it."""
    return {
        "type": "auth_required",
        "reason": "scope_upgrade",
        "attempt": 2,
        "auth_request_id": "auth-request-a",
        "allowed_decisions": ["respond"],
        "items": [
            {
                "resource_type": "mcp_server",
                "resource_id": SERVER,
                "resource_name": "Slack",
                "tool_names": ["post_message"],
                "credential_id": "cred-1",
                "definition_key": "mcp_oauth2",
                "fixable_by": "me",
                "connect": {"kind": "oauth", "scope": "chat:write"},
            },
            {
                "resource_type": "tool",
                "resource_id": TOOL,
                "resource_name": "Jira",
                "tool_names": ["create_issue"],
                "credential_id": "cred-2",
                "fixable_by": "owner",
                "connect": {"kind": "notify_owner"},
            },
        ],
    }


PREVIOUS_CARD = {
    "type": "auth_required",
    "reason": "scope_upgrade",
    "attempt": 2,
    "items": [
        {
            "resource_name": "Slack",
            "resource_type": "mcp_server",
            "tool_names": ["post_message"],
            "fixable_by": "me",
            "credential_id": "cred-1",
            "connect": {"kind": "oauth"},
        },
        {
            "resource_name": "Jira",
            "resource_type": "tool",
            "tool_names": ["create_issue"],
            "fixable_by": "owner",
        },
    ],
    "auth_request_id": "auth-request-a",
}
"""The card data the previous release sent for ``_guard_payload()``."""


def _card(payload: dict[str, Any]) -> dict[str, Any]:
    fields = interrupt_fields(payload)
    assert fields["reason"] == "moldy.auth_required"
    return fields["metadata"]["moldy"]


@pytest.fixture
def card_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)


@pytest.fixture
def card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)


@pytest.mark.usefixtures("card_off")
def test_with_the_card_flag_off_the_items_are_the_previous_cards() -> None:
    assert _card(_guard_payload()) == PREVIOUS_CARD


@pytest.mark.usefixtures("card_off")
def test_with_the_card_flag_off_a_projected_card_projected_again_stays_the_previous_card() -> None:
    """The conversation snapshot projects a paused run's already projected prompt again."""
    first = _card(_guard_payload())

    assert _card(first) == PREVIOUS_CARD


@pytest.mark.usefixtures("card_on")
def test_with_the_card_flag_on_the_items_carry_the_requirement() -> None:
    mine, owner = _card(_guard_payload())["items"]

    assert mine["connect"] == {"kind": "oauth", "scope": "chat:write"}
    assert mine["connection"]["resource"] == {"type": "mcp_server", "id": SERVER, "name": "Slack"}
    assert mine["connection"]["connect"]["scope"] == "chat:write"
    assert owner["connection"]["fixable_by"] == "owner"
    assert {key: value for key, value in mine.items() if key != "connection"} == {
        **PREVIOUS_CARD["items"][0],
        "connect": {"kind": "oauth", "scope": "chat:write"},
    }


@pytest.mark.usefixtures("card_on")
def test_with_the_card_flag_on_a_projected_card_keeps_its_requirement() -> None:
    first = _card(_guard_payload())

    assert _card(first) == first


@pytest.mark.usefixtures("card_off")
def test_a_wait_processed_under_card_semantics_keeps_the_requirement() -> None:
    """Rollout: active waits are handled to the end after the card flag is turned off."""
    with card_semantics():
        mine, owner = _card(_guard_payload())["items"]

    assert mine["connection"]["resource"]["id"] == SERVER
    assert mine["connect"]["scope"] == "chat:write"
    assert "connection" in owner
    assert _card(_guard_payload()) == PREVIOUS_CARD


@pytest.mark.asyncio
@pytest.mark.parametrize("card", [False, True])
async def test_the_snapshot_shows_a_paused_runs_card_as_the_card_flag_says(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch, card: bool
) -> None:
    """History restore and a tab opened later read the paused run's card from the snapshot."""
    monkeypatch.setattr(checkpointer, "_checkpointer", chat.saver)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", card)
    chat.run.source, chat.run.run_source = "chat", "CHAT"
    await chat.db.commit()
    tool = await _tool(chat.db, chat.conversation.id)
    ids = await _pause(chat, guard=_auth(tool))
    conversation = await chat.db.get_one(Conversation, chat.conversation.id)

    snapshot = await load_ag_ui_snapshot(chat.db, conversation, chat.context)

    dumped = snapshot.model_dump(by_alias=True, mode="json")
    (shown,) = [item for item in dumped["interrupts"] if item["id"] == ids["guard"]]
    (item,) = shown["metadata"]["moldy"]["items"]
    previous = {
        "resource_name": tool.name,
        "resource_type": "tool",
        "tool_names": [tool.name],
        "fixable_by": "me",
        "connect": {"kind": "binding"},
    }
    if card:
        assert item.pop("connection")["resource"] == {
            "type": "tool",
            "id": str(tool.id),
            "name": tool.name,
        }
    assert item == previous


def _stored_before_this_release() -> dict[str, Any]:
    """The guard's payload as the previous release stored it: no ``resource_id`` and no
    ``definition_key``, so nothing names the exact resource to connect."""
    payload = _guard_payload()
    for item in payload["items"]:
        item.pop("resource_id")
        item.pop("definition_key", None)
        item["connect"].pop("scope", None)
    return payload


@pytest.mark.usefixtures("card_on")
@pytest.mark.parametrize("projected", [False, True])
def test_with_the_card_flag_on_an_item_stored_before_this_release_keeps_the_previous_card(
    projected: bool,
) -> None:
    """S13, 1-A10b, 1-A26: an interrupt the previous release stored (or projected) names no
    resource to connect, so its items stay the previous card's items: the client shows the
    previous card with its connect paths (the agent's connection dialog, the OAuth
    reconnect, the settings link) and its retry, skip and cancel answers, instead of a
    connection card with nothing to connect."""
    stored = _stored_before_this_release()

    card = _card(PREVIOUS_CARD if projected else stored)

    assert all("connection" not in item for item in card["items"])
    assert card == PREVIOUS_CARD


@pytest.mark.asyncio
async def test_the_snapshot_restores_a_card_stored_before_this_release_as_the_previous_card(
    chat: PausedChat, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S13: history restore of a run paused by the previous release, with the card flag on."""
    monkeypatch.setattr(checkpointer, "_checkpointer", chat.saver)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    chat.run.source, chat.run.run_source = "chat", "CHAT"
    await chat.db.commit()
    tool = await _tool(chat.db, chat.conversation.id)
    old = _auth(tool)
    for item in old["items"]:
        item.pop("resource_id")
        item.pop("definition_key")
    ids = await _pause(chat, guard=old)
    conversation = await chat.db.get_one(Conversation, chat.conversation.id)

    snapshot = await load_ag_ui_snapshot(chat.db, conversation, chat.context)

    dumped = snapshot.model_dump(by_alias=True, mode="json")
    (shown,) = [item for item in dumped["interrupts"] if item["id"] == ids["guard"]]
    assert shown["metadata"]["moldy"]["items"] == [
        {
            "resource_name": tool.name,
            "resource_type": "tool",
            "tool_names": [tool.name],
            "fixable_by": "me",
            "connect": {"kind": "binding"},
        }
    ]
