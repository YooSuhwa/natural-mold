"""Background queue dispatch treats a no-longer-executable conversation as nothing to do."""

from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from app.services import conversation_run_queue_worker as worker
from tests.integration._seed import seed_conversation_with_agent


def _install(monkeypatch: pytest.MonkeyPatch, error: HTTPException) -> tuple[AsyncMock, AsyncMock]:
    claim = AsyncMock(side_effect=error)
    launch = AsyncMock()
    monkeypatch.setattr(worker.conversation_run_queue_service, "claim_next_input", claim)
    monkeypatch.setattr(worker, "launch_claimed_input", launch)
    return claim, launch


async def test_archived_conversation_dispatches_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    # Given: the claim refuses the conversation with the queue's opaque 404 (org archived).
    claim, launch = _install(monkeypatch, HTTPException(status_code=404, detail="gone"))
    conversation_id = await seed_conversation_with_agent()
    # When: a finished run's teardown dispatches the next queued input.
    # Then: nothing is launched and the teardown does not raise.
    assert await worker.dispatch_next_for_conversation(conversation_id) is None
    claim.assert_awaited_once()
    launch.assert_not_awaited()


async def test_other_claim_errors_still_propagate(monkeypatch: pytest.MonkeyPatch) -> None:
    claim, launch = _install(monkeypatch, HTTPException(status_code=409, detail="conflict"))
    conversation_id = await seed_conversation_with_agent()
    with pytest.raises(HTTPException) as error:
        await worker.dispatch_next_for_conversation(conversation_id)
    assert error.value.status_code == 409
    claim.assert_awaited_once()
    launch.assert_not_awaited()
