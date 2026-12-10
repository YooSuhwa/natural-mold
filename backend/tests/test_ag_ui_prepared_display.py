"""Cache reuse depends on the current journal and authorized projection."""

from datetime import datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from app.agent_runtime.ag_ui_visibility import ChildVisibility
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services import ag_ui_prepared_display as prepared
from app.services import ag_ui_read_cursor as cursors
from app.services.ag_ui_read_target import ReadTarget


@pytest.mark.asyncio
async def test_prepared_display_matches_current_scope_trace_and_secrets(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keys = (SimpleNamespace(raw=b"prepared-display-test-key" * 2),)
    monkeypatch.setattr(prepared, "get_keys", lambda: keys)
    monkeypatch.setattr(cursors, "get_keys", lambda: keys)
    conversation = Conversation(id=uuid4())
    run = ConversationRun(id=uuid4())
    scope = cursors.CursorScope(str(conversation.id), "run", str(run.id), "1", "branch", "grant")
    target = ReadTarget(
        public_id="run",
        run=run,
        input_id=None,
        input_status=None,
        position=None,
        revision=None,
        version="1",
        parent_public_id=None,
        scope=scope,
        visibility=ChildVisibility(False, frozenset(), frozenset()),
        artifacts=frozenset(),
    )
    cursor = cursors.frame_cursor(
        scope, ordinal=2, frame=0, source_id="end", generation="journal", kind="terminal"
    )
    revision = datetime(2026, 12, 1)
    payload = {
        "version": 1,
        "scope": scope.fingerprint.hex(),
        "redaction": prepared._redaction_tag({"current"}),
        "trace_revision": revision.isoformat(),
        "cursor": cursor,
        "messages": [{"role": "assistant", "id": "reply", "content": "visible"}],
        "message_links": {},
        "todos": [],
    }
    db = AsyncMock()
    db.execute.return_value = [(str(run.id), revision, payload)]
    targets = {run.id: target}
    rows = await prepared.load_prepared_run_displays(db, conversation, targets, {"current"})
    assert rows[run.id].messages == payload["messages"]
    assert rows[run.id].cursor == cursor
    assert not await prepared.load_prepared_run_displays(db, conversation, targets, {"different"})

    db.execute.return_value = [(str(run.id), revision + timedelta(seconds=1), payload)]
    assert not await prepared.load_prepared_run_displays(db, conversation, targets, {"current"})

    db.execute.return_value = [(str(run.id), revision, {**payload, "scope": "different"})]
    assert not await prepared.load_prepared_run_displays(db, conversation, targets, {"current"})
