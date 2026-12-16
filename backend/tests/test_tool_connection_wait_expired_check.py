"""A wait past ``expires_at`` never continues (2-5, 2-A11; data "waiting|verifying ──expires_at
경과──▶ expired"), whatever the cleanup's batch size and whenever the connection lands.

The check job's cycle, the claim, the requirement check and the cleanup are real; only the
queue wake-up is a spy, so a released input counts as the run it would start.
"""

from __future__ import annotations

from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import ag_ui_server_submission
from app.services import tool_connection_wait_worker as worker
from app.services.tool_connection_wait_open import record_checkpoint_wait
from app.services.tool_connection_waits import request_checks, request_checks_after_change
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID
from tests.test_ag_ui_pending_checkpoint import PausedChat
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_tool_connection_wait_check_p9 import (
    _bind,
    _credential,
    _reload,
    _setup,
    _tick,
    _tool,
    leader,
    woken,
)
from tests.test_tool_connection_wait_checkpoint_p15 import (
    _auth,
    _pause,
    _resume_runs,
    launched,
    web_chat,
)
from tests.test_tool_connection_wait_submission_p10 import _inputs, _receipts, _retry_wait

pytestmark = pytest.mark.asyncio

__all__ = ["chat", "launched", "leader", "web_chat", "woken"]


async def _input_status(db: AsyncSession, wait: ToolConnectionWait) -> str:
    queued = await db.get_one(ConversationRunInput, wait.input_id, populate_existing=True)
    return queued.status


async def _late_connection(db: AsyncSession, count: int) -> list[ToolConnectionWait]:
    """``count`` conversations of one company, each with a question waiting for its tool,
    all past their expiry; then the user connects every tool."""
    now = utc_now_naive()
    waits = []
    credential = await _credential(db)
    for n in range(count):
        _, tool, wait = await _setup(
            db, status="waiting", expires_at=now - timedelta(minutes=1, seconds=n)
        )
        await _bind(db, tool, credential)
        waits.append(wait)
    await request_checks_after_change(
        db,
        tenant_id=TEST_TENANT_ID,
        credential_id=credential.id,
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
    )
    return waits


@pytest.mark.parametrize("count", [20, 21, 41])
async def test_a_late_connection_never_runs_an_expired_question(
    db: AsyncSession, woken: list[UUID], count: int
) -> None:
    """C04/S01: more expired waits than one cleanup batch. Every wait ends expired with its
    input canceled; none is released to the queue."""
    waits = await _late_connection(db, count)
    assert {(await _reload(db, wait)).status for wait in waits} == {"verifying"}

    for _ in range(4):
        await _tick()

    ended = [await _reload(db, wait) for wait in waits]
    assert [wait.status for wait in ended] == ["expired"] * count
    assert [wait.continuation for wait in ended] == [None] * count
    assert [await _input_status(db, wait) for wait in waits] == ["canceled"] * count


async def test_a_wait_that_expires_during_its_check_is_not_released(
    db: AsyncSession, woken: list[UUID]
) -> None:
    """C04: claimed before its expiry, the check finishes after it. The finish does not
    release the input; the next cycle expires the wait and cancels the input."""
    conversation_id, tool, wait = await _setup(
        db, status="verifying", expires_at=utc_now_naive() + timedelta(minutes=5)
    )
    await _bind(db, tool, await _credential(db))
    (claimed,) = await worker.claim_due_waits(db, TEST_TENANT_ID)
    row = await _reload(db, wait)
    row.expires_at = utc_now_naive() - timedelta(seconds=1)
    await db.commit()

    await worker.process_claimed_wait(claimed)

    checked = await _reload(db, wait)
    assert checked.status != "released"
    assert checked.continuation is None
    assert await _input_status(db, wait) == "pending"
    assert woken == []

    await _tick()

    ended = await _reload(db, wait)
    assert (ended.status, ended.continuation) == ("expired", None)
    assert await _input_status(db, wait) == "canceled"
    assert woken == [conversation_id]


async def _expire_claimed(db: AsyncSession, wait_id: UUID) -> worker.ClaimedWait:
    """Claim the wait for its check before its expiry, then let the expiry pass."""
    (claimed,) = await worker.claim_due_waits(db, TEST_TENANT_ID)
    assert claimed.id == wait_id
    row = await db.get_one(ToolConnectionWait, wait_id, populate_existing=True)
    row.expires_at = utc_now_naive() - timedelta(seconds=1)
    await db.commit()
    return claimed


async def test_a_retry_wait_that_expires_during_its_check_is_not_retried(
    db: AsyncSession, woken: list[UUID], monkeypatch: pytest.MonkeyPatch
) -> None:
    """C04, 2-A11 (retry): the finish neither continues the wait nor submits the retry;
    the next cycle expires it and the failed input stays failed."""
    submitted: list[UUID] = []

    async def spy(conversation_id: UUID) -> None:
        submitted.append(conversation_id)

    monkeypatch.setattr(ag_ui_server_submission, "dispatch_next_for_conversation", spy)
    conversation_id, _, failed, wait = await _retry_wait(db)
    claimed = await _expire_claimed(db, wait.id)

    await worker.process_claimed_wait(claimed)

    checked = await _reload(db, wait)
    assert checked.status not in ("continuing", "released")
    assert (checked.continuation, checked.lease_token) == (None, None)
    assert await _receipts(db, conversation_id) == []
    assert [queued.id for queued in await _inputs(db, conversation_id)] == [failed.id]
    assert (woken, submitted) == ([], [])

    await _tick()

    ended = await _reload(db, wait)
    assert (ended.status, ended.continuation) == ("expired", None)
    assert await _receipts(db, conversation_id) == []
    assert [queued.status for queued in await _inputs(db, conversation_id)] == ["failed"]
    assert submitted == []


async def test_a_checkpoint_wait_that_expires_during_its_check_is_not_resumed(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """C04, 2-A11 (checkpoint): a check was asked for and the connection is in place, but
    the check finishes after the expiry. No resume command; the next cycle expires the
    wait and the run stays interrupted."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    await _pause(chat, guard=_auth(tool))
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    await _bind(db, tool, await _credential(db))
    await request_checks(db, {wait_id})
    await db.commit()
    claimed = await _expire_claimed(db, wait_id)
    assert claimed.seq > 0

    await worker.process_claimed_wait(claimed)

    checked = await db.get_one(ToolConnectionWait, wait_id, populate_existing=True)
    assert checked.status not in ("continuing", "released")
    assert (checked.continuation, checked.lease_token) == (None, None)
    assert await _resume_runs(db, run_id) == []
    assert await _receipts(db, chat.conversation.id) == []
    assert launched == []

    await _tick()

    ended = await db.get_one(ToolConnectionWait, wait_id, populate_existing=True)
    assert (ended.status, ended.continuation) == ("expired", None)
    assert await _resume_runs(db, run_id) == []
    assert launched == []
    assert (await db.get_one(ConversationRun, run_id, populate_existing=True)).status == (
        "interrupted"
    )


async def test_the_claim_leaves_an_expired_wait_to_the_cleanup(db: AsyncSession) -> None:
    """C04: a due ``verifying`` wait past its expiry is not claimed for a check."""
    _, tool, wait = await _setup(
        db, status="verifying", expires_at=utc_now_naive() - timedelta(seconds=1)
    )
    await _bind(db, tool, await _credential(db))

    assert await worker.claim_due_waits(db, TEST_TENANT_ID) == []
    assert (await _reload(db, wait)).lease_token is None
