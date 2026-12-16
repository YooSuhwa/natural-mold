"""What a wait card reads on every tab and device (2-5, 2-7): whether a check was asked
for, and whether the user's own retry ended a retry wait.

The send, the failed launch, the user's retry, the check job, the key save, the wait
calls, the rollback command and the snapshot are real; the queue wake-ups after a commit
are spies.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_tool_connection_waits as job
from app.error_codes import file_not_found
from app.models.conversation_run import utc_now_naive
from app.models.conversation_run_input import ConversationRunInput
from app.services import ag_ui_start, conversation_run_queue_service
from app.services import tool_connection_wait_cleanup as cleanup
from app.services import tool_connection_wait_worker as worker
from tests.integration._seed import seed_conversation_with_agent
from tests.test_connection_card_queue_p4 import executed  # noqa: F401
from tests.test_tool_connection_wait_api_p8 import _path, _snapshot_waits, _wait
from tests.test_tool_connection_wait_check_p9 import _reload, _tool
from tests.test_tool_connection_wait_retry_p11 import (
    OWNER,
    _claim,
    _connect,
    _failed_with_a_wait,
    _inputs,
    _press_retry,
    waits,  # noqa: F401
)
from tests.test_tool_connection_wait_start_p11 import _body, _post

pytestmark = pytest.mark.asyncio

SENT_TEXT = "고객 정보 찾아줘"


async def _seen(
    client: AsyncClient, conversation_id: UUID, wait_id: UUID
) -> list[tuple[str, str | None, bool]]:
    """``(status, last outcome, check requested)`` as the wait GET and the snapshot that
    another device restores the card from show them."""
    body = (await client.get(_path(conversation_id, wait_id))).json()
    listed = await _snapshot_waits(conversation_id)
    [item] = [item for item in listed if item["waitId"] == str(wait_id)]
    return [
        (body["status"], body["last_outcome"], body["check_requested"]),
        (item["status"], item["lastOutcome"], item["checkRequested"]),
    ]


async def _waiting_send(client: AsyncClient, db: AsyncSession) -> tuple[UUID, UUID]:
    """A browser send whose required tool is not connected waits (2-2)."""
    conversation_id = await seed_conversation_with_agent()
    await _tool(db, conversation_id)
    sent = await _post(client, conversation_id, _body(conversation_id))
    assert sent.status_code == 200, sent.text
    return conversation_id, UUID(sent.json()["connectionWait"]["waitId"])


async def test_no_check_is_requested_until_the_card_asks_for_one(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-5, 2-7, 2-A13: a new wait and the check job's own check leave ``check_requested``
    false, so no card says the connection is still missing before anything was tried.
    The card's check turns it true in the check, GET and cancel answers and in the
    snapshot, so every device shows that the connection is not there yet."""
    conversation_id, wait_id = await _waiting_send(client, db)

    assert await _seen(client, conversation_id, wait_id) == [("verifying", None, False)] * 2
    await job.check_due_tool_connection_waits()
    assert await _seen(client, conversation_id, wait_id) == [("waiting", "unresolved", False)] * 2

    checked = await client.post(_path(conversation_id, wait_id, "check"))

    assert checked.status_code == 202
    assert (checked.json()["status"], checked.json()["check_requested"]) == ("verifying", True)
    await job.check_due_tool_connection_waits()
    assert await _seen(client, conversation_id, wait_id) == [("waiting", "unresolved", True)] * 2
    canceled = await client.post(_path(conversation_id, wait_id, "cancel"))
    assert canceled.status_code == 200
    assert (canceled.json()["status"], canceled.json()["check_requested"]) == ("canceled", True)


async def test_a_key_saved_on_another_device_asks_for_the_check_every_card_reads(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A7, 2-A13: the key is saved elsewhere, no card asked for anything, and the tool
    has no binding yet. The key save asks for the check, the check job finds the tool
    still unconnected, and the GET and the snapshot say a check was asked for, so the
    card on every device says it is not connected yet."""
    conversation_id, wait_id = await _waiting_send(client, db)
    await job.check_due_tool_connection_waits()
    assert await _seen(client, conversation_id, wait_id) == [("waiting", "unresolved", False)] * 2

    saved = await client.post(
        "/api/credentials",
        json={"definition_key": "http_bearer", "name": "CRM key", "data": {"token": "t"}},
    )

    assert saved.status_code == 201, saved.text
    assert await _seen(client, conversation_id, wait_id) == [("verifying", "unresolved", True)] * 2
    await job.check_due_tool_connection_waits()
    assert await _seen(client, conversation_id, wait_id) == [("waiting", "unresolved", True)] * 2


async def test_the_users_own_retry_ends_the_retry_wait_as_carried_on(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A20h, 2-7: "다시 시도" on the failed bubble ends the retry wait ``superseded`` with
    ``continuation="retry_submitted"`` in the retry's acceptance, so every tab reads that
    the request went on as the user's retry: the GET gives no text to put back and the
    snapshot carries the marker. The marker names no continuation input or run: the
    queue claim of the user's retry fills nothing in, and that retry stays the user's own
    (2-A17c)."""
    conversation_id, tool, failed, _, wait = await _failed_with_a_wait(db)
    await _connect(db, tool)

    pressed = await _press_retry(client, conversation_id, failed.id)

    assert pressed.status_code == 200, pressed.text
    retried = await db.get_one(
        ConversationRunInput, UUID(pressed.json()["inputId"]), populate_existing=True
    )
    assert (retried.status, retried.run_id is not None) == ("claimed", True)
    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("superseded", "retry_submitted")
    assert (done.continuation_input_id, done.continuation_run_id) == (None, None)
    response = await client.get(_path(conversation_id, wait.id))
    assert response.status_code == 200
    body = response.json()
    assert (body["status"], body["continuation"], body["input_text"]) == (
        "superseded",
        "retry_submitted",
        None,
    )
    [item] = await _snapshot_waits(conversation_id)
    assert (item["waitId"], item["status"], item["continuation"]) == (
        str(wait.id),
        "superseded",
        "retry_submitted",
    )


async def test_a_retry_refused_in_its_acceptance_leaves_the_wait_as_it_was(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-5: the wait ends in the retry's acceptance transaction, so a retry refused after
    the wait was ended there (a file the retry carries is gone) leaves the wait active
    without a marker: the card keeps waiting and the server can still carry it on."""
    conversation_id, tool, failed, _, wait = await _failed_with_a_wait(db)
    await _connect(db, tool)

    async def gone(*_args: object, **_kwargs: object) -> None:
        raise file_not_found()

    monkeypatch.setattr(ag_ui_start, "authorize_start_attachments", gone)

    pressed = await _press_retry(client, conversation_id, failed.id)

    assert pressed.status_code == 404, pressed.text
    kept = await _reload(db, wait)
    assert (kept.status, kept.continuation) == ("verifying", None)
    assert [row.id for row in await _inputs(db, conversation_id)] == [failed.id]


@pytest.mark.parametrize("ended_by", ["cleanup", "target_check", "submission"])
async def test_a_retry_wait_another_request_ended_gives_the_sent_text_back(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch, ended_by: str
) -> None:
    """2-A22: an interrupt input sent while the retry wait waits runs first, so the failed
    run is no longer the latest and the check job ends the wait ``superseded``: by its
    cleanup (a waiting wait), by its target check (a wait it holds), or by the refusal of
    its own retry (the tool was connected, and the interrupt ran after the target check,
    before the submission). No continuation is recorded, so every tab puts the sent text
    back and says another request came first."""
    conversation_id, tool, _, _, wait = await _failed_with_a_wait(db)
    await job.check_due_tool_connection_waits()
    assert (await _reload(db, wait)).status == "waiting"
    interrupt = await conversation_run_queue_service.enqueue_input(
        db,
        conversation_id=conversation_id,
        context=OWNER,
        client_request_id=f"request-{uuid4()}",
        source="chat",
        input_payload={"messages": [{"role": "user", "content": "이것부터 해줘"}]},
        attachment_ids=[],
        checkpoint_id=None,
        priority=100,
    )
    await db.commit()

    async def interrupt_runs() -> None:
        ran = await _claim(db, conversation_id)
        assert ran is not None and ran.id == interrupt.id

    if ended_by == "submission":
        submit = worker.submit_continuation

        async def interrupt_first(*args: Any) -> None:
            await interrupt_runs()
            await submit(*args)

        monkeypatch.setattr(worker, "submit_continuation", interrupt_first)
        await _connect(db, tool)
        assert (await client.post(_path(conversation_id, wait.id, "check"))).status_code == 202
    else:
        await interrupt_runs()
    if ended_by == "target_check":
        held = await _reload(db, wait)
        held.status, held.lease_token = "continuing", uuid4()
        held.lease_until = utc_now_naive() - timedelta(seconds=1)
        await db.commit()

    await job.check_due_tool_connection_waits()

    done = await _reload(db, wait)
    assert (done.status, done.continuation) == ("superseded", None)
    body = (await client.get(_path(conversation_id, wait.id))).json()
    assert (body["continuation"], body["input_text"]) == (None, SENT_TEXT)
    [item] = await _snapshot_waits(conversation_id)
    assert (item["status"], item["continuation"]) == ("superseded", None)


async def test_a_retry_wait_the_user_retried_is_neither_hidden_nor_rolled_back(
    client: AsyncClient, db: AsyncSession
) -> None:
    """Rollout "되돌리기" and the hiding of rolled-back waits read ``rolled_back`` only: a
    retry wait the user's retry ended stays ``superseded`` with its marker, readable by GET
    and listed in the snapshot, and the rollback command ends only the active wait."""
    conversation_id = await seed_conversation_with_agent()
    retried = await _wait(
        db, conversation_id, kind="retry", status="superseded", continuation="retry_submitted"
    )
    active = await _wait(db, conversation_id, status="waiting")

    assert await cleanup.release_all_waits() == 1

    row = await _reload(db, retried)
    assert (row.status, row.continuation) == ("superseded", "retry_submitted")
    assert (await _reload(db, active)).continuation == "rolled_back"
    response = await client.get(_path(conversation_id, retried.id))
    assert response.status_code == 200
    assert response.json()["continuation"] == "retry_submitted"
    assert [item["waitId"] for item in await _snapshot_waits(conversation_id)] == [str(retried.id)]
