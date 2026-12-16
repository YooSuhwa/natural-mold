"""G-02 on the deferred AG-UI delivery: only a resume that ends the run skips the gate.

A connection card's cancel and an answer rejecting every call leave a blocked agent's run;
a question answered with the text "cancel", a retry or an approval continue it and keep
``409 agent_not_ready``. A stored resume without recorded slot kinds keeps the previous
rule, so its pending connection cancel is never refused.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

import pytest

from app.services import ag_ui_deferred_delivery
from tests import test_connection_card_deferred_p4 as p4
from tests.test_ag_ui_pending_checkpoint import PausedChat, question
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_connection_card_deferred_p4 import _card_on as _card_on
from tests.test_tool_connection_wait_check_p9 import _bind, _credential, _tool
from tests.test_tool_connection_wait_checkpoint_p15 import (
    REJECTABLE,
    _answer,
    _auth,
    _pause,
    _resume_runs,
    launched,
    web_chat,
)

pytestmark = pytest.mark.asyncio

__all__ = ["_card_on", "chat", "launched", "web_chat"]


def _gate(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    asked: list[UUID] = []

    async def gate(_db: Any, _context: Any, agent_id: UUID, **_: Any) -> None:
        asked.append(agent_id)

    monkeypatch.setattr(ag_ui_deferred_delivery, "require_agent_ready", gate)
    return asked


@pytest.mark.parametrize(
    ("slot", "decisions", "legacy", "gated"),
    [
        ("question", [{"type": "respond", "message": "cancel"}], False, True),
        ("guard", [{"type": "respond", "message": "cancel", "attempt": 1}], False, False),
        ("guard", [{"type": "respond", "message": "retry", "attempt": 1}], False, True),
        ("review", [{"type": "reject", "message": "no"}], False, False),
        ("review", [{"type": "approve"}], False, True),
        ("guard", [{"type": "respond", "message": "cancel", "attempt": 1}], True, False),
    ],
    ids=[
        "question-cancel",
        "connection-cancel",
        "connection-retry",
        "reject-all",
        "approve",
        "legacy-connection-cancel",
    ],
)
async def test_the_delivery_asks_readiness_unless_the_resume_ends_the_run(
    web_chat: PausedChat,
    launched: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    slot: str,
    decisions: list[dict[str, Any]],
    legacy: bool,
    gated: bool,
) -> None:
    chat, db = web_chat, web_chat.db
    p4._streams(monkeypatch)
    tool = await _tool(db, chat.conversation.id, "calendar")
    await _bind(db, tool, await _credential(db))
    asked_for = {"question": question("Which day?"), "guard": _auth(tool), "review": REJECTABLE}
    ids = await _pause(chat, **{slot: asked_for[slot]})
    await _answer(
        chat,
        {"interruptId": ids[slot], "status": "resolved", "payload": {"decisions": decisions}},
    )
    (resumed,) = await _resume_runs(db, chat.run.id)
    if legacy:
        resumed.metadata_json = {
            key: value
            for key, value in (resumed.metadata_json or {}).items()
            if key not in {"resumed_interrupt_ids", "resume_decisions"}
        }
        await db.commit()
    asked = _gate(monkeypatch)

    await p4._deliver(resumed.id)

    assert asked == ([chat.conversation.agent_id] if gated else [])
