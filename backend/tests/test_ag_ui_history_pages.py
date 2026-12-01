"""The UI page cursor follows the same authorized transcript as the full snapshot."""

from uuid import uuid4

import pytest

from app.exceptions import ConflictError
from app.schemas.ag_ui_snapshot import AgUiSnapshot
from app.services.ag_ui_history_pages import history_page


def _history(turns: int = 3) -> AgUiSnapshot:
    thread = str(uuid4())
    messages = []
    links = []
    display = []
    parent = None
    for index in range(1, turns * 2 + 1):
        mid = str(uuid4())
        role = "user" if index % 2 else "assistant"
        messages.append({"id": mid, "role": role, "content": f"message {index}"})
        links.append({"messageId": mid, "uiMessageId": mid, "parentMessageId": parent})
        display.append(
            {
                "id": mid,
                "role": role,
                "content": "",
                "conversation_id": thread,
                "created_at": "2026-12-01T00:00:00Z",
            }
        )
        parent = mid
    return AgUiSnapshot.model_validate(
        {
            "threadId": thread,
            "checkpointId": "head",
            "activeTipMessageId": parent,
            "messages": messages,
            "messageLinks": links,
            "display": {
                "conversation_source": "ui",
                "messages": display,
                "total_estimated_cost": 12,
            },
        }
    )


def test_history_pages_preserve_order_display_metadata_and_parent_edges() -> None:
    source = _history()
    page = history_page(source, before=None, turns=1)
    assert page.older_cursor == source.messages[4].id
    assert page.history.message_links[0].parent_message_id is None
    assert page.history.display is not None
    assert len(page.history.display.messages) == 2
    assert page.history.display.total_estimated_cost == 12
    newer = history_page(source, before=page.older_cursor, turns=1)
    assert newer.history.active_tip_message_id == page.older_tip_message_id
    assert newer.history.messages + page.history.messages == source.messages[2:]
    earliest = history_page(source, before=newer.older_cursor, turns=1)
    assert earliest.older_cursor is None
    assert earliest.history.messages + newer.history.messages + page.history.messages == (
        source.messages
    )


@pytest.mark.parametrize(("total_turns", "page_size"), [(3, 2), (11, 10)])
def test_history_pages_return_a_short_first_page(total_turns: int, page_size: int) -> None:
    source = _history(total_turns)
    latest = history_page(source, before=None, turns=page_size)
    assert latest.older_cursor == source.messages[2].id

    first = history_page(source, before=latest.older_cursor, turns=page_size)
    assert first.older_cursor is None
    assert first.history.active_tip_message_id == latest.older_tip_message_id
    assert first.history.messages == source.messages[:2]
    assert first.history.messages + latest.history.messages == source.messages
    assert first.history.display is not None
    assert source.display is not None
    assert first.history.display.messages == source.display.messages[:2]


def test_invalid_anchor_and_active_transcript_keep_the_snapshot_recovery_contract() -> None:
    source = _history()
    with pytest.raises(ConflictError, match="스냅샷"):
        history_page(source, before=source.messages[-1].id, turns=1)
    active = source.model_copy(update={"active_run_id": "live-run"})
    assert history_page(active, before=None, turns=1).history == active
    with pytest.raises(ConflictError, match="스냅샷"):
        history_page(active, before=source.messages[-2].id, turns=1)
