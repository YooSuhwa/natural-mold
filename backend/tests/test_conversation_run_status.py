"""An approval that can no longer be answered must not hold future inbox work."""

from datetime import UTC, datetime, timedelta

import pytest

from app.approvals import service as approvals
from app.conversation_runs.status import conversation_status
from tests.authz.g03_support import approval_payload
from tests.test_ag_ui_pending_checkpoint import PausedChat
from tests.test_ag_ui_pending_checkpoint import chat as chat


@pytest.mark.parametrize("active", [True, False])
async def test_only_actionable_approval_interrupts_the_conversation(
    chat: PausedChat, active: bool
) -> None:
    run = chat.run
    run.is_active = active
    run.status = "running" if active else "interrupted"
    run.interrupt_id = "slot"
    (approval,) = await approvals.record_pending(
        chat.db,
        run,
        [approvals.PendingInterrupt("slot", approval_payload())],
        origin=approvals.RunOrigin(),
    )
    await chat.db.commit()
    assert await conversation_status(chat.db, chat.conversation.id, chat.context) == "interrupted"
    approval.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await chat.db.commit()
    assert await conversation_status(chat.db, chat.conversation.id, chat.context) == (
        "busy" if active else "idle"
    )
