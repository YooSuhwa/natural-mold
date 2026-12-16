"""A checkpoint wait resumes only when every requirement its run was refused for holds now
(3-2 "연결 요구 항목마다 다시 확인", S02), and a connection made before the wait was saved
still resumes it once (3-A1, S05).

The run pauses on real graph interrupts in an in-memory checkpointer; the wait recording,
the check job and the server's resume acceptance are real. Only the launch of the accepted
resume run and the queue wake-ups are spies (``launched``).
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from sqlalchemy import delete, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_run import utc_now_naive
from app.models.credential import Credential
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import Tool
from app.services import tool_connection_wait_open as opening
from app.services.tool_connection_wait_open import record_checkpoint_wait
from app.services.tool_connection_waits import request_checks, request_checks_after_change
from tests.test_ag_ui_pending_checkpoint import PausedChat
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_tool_connection_wait_check_p9 import _bind, _credential
from tests.test_tool_connection_wait_checkpoint_p15 import (
    _auth,
    _pause,
    _resume_runs,
    _tick,
    _tool,
    _waits,
    launched,
    web_chat,
)

pytestmark = pytest.mark.asyncio

__all__ = ["chat", "launched", "web_chat"]


def _step_up(tool: Tool, credential: Credential, scopes: dict[str, str]) -> dict[str, Any]:
    """One scope step-up interrupt for two actions of one resource, each asking its scope
    (the shape ``connection_guard_items.bundle`` gives two step-ups of one step)."""
    items = [
        {
            "reason": "scope_upgrade",
            "resource_type": "tool",
            "resource_id": str(tool.id),
            "resource_name": tool.name,
            "tool_names": [action],
            "credential_id": str(credential.id),
            "definition_key": "http_bearer",
            "fixable_by": "me",
            "connect": {"kind": "oauth", "scope": scope},
        }
        for action, scope in scopes.items()
    ]
    return {
        "type": "auth_required",
        "reason": "scope_upgrade",
        "items": items,
        "allowed_decisions": ["respond"],
        "auth_request_id": "auth-scope",
        "attempt": 1,
    }


async def _rebind(db: AsyncSession, tool: Tool, credential: Credential) -> None:
    await db.execute(
        update(ResourceCredentialBinding)
        .where(ResourceCredentialBinding.resource_id == tool.id)
        .values(credential_id=credential.id)
    )
    await db.commit()


async def _check(db: AsyncSession, wait_id: UUID) -> None:
    await request_checks(db, {wait_id})
    await db.commit()
    await _tick()


def _scopes(requirements: list[dict[str, Any]]) -> set[str]:
    return {
        part
        for item in requirements
        for part in str((item.get("connect") or {}).get("scope") or "").split()
    }


@pytest.mark.parametrize("lost", ["unbound", "auth_needed"])
async def test_a_connection_lost_after_its_check_holds_the_resume(
    web_chat: PausedChat, launched: list[UUID], lost: str
) -> None:
    """S02: A is connected (the wait then shows only B), A is lost again, B is connected.
    Nothing resumes until A is back; then the run resumes once."""
    chat, db = web_chat, web_chat.db
    a = await _tool(db, chat.conversation.id, "calendar")
    b = await _tool(db, chat.conversation.id, "docs")
    await _pause(chat, calendar=_auth(a), docs=_auth(b, request="auth-b"))
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    first = await _credential(db)
    await _bind(db, a, first)
    await _check(db, wait_id)
    (mid,) = await _waits(db, run_id)
    assert mid.status == "waiting"
    assert [item["resource"]["id"] for item in mid.requirements] == [str(b.id)]

    if lost == "unbound":
        await db.execute(
            delete(ResourceCredentialBinding).where(ResourceCredentialBinding.resource_id == a.id)
        )
    else:
        first.status = "auth_needed"
    await db.commit()
    await _bind(db, b, await _credential(db))
    await _check(db, wait_id)

    (held,) = await _waits(db, run_id)
    assert (held.status, await _resume_runs(db, run_id), launched) == ("waiting", [], [])
    assert str(a.id) in {item["resource"]["id"] for item in held.requirements}

    if lost == "unbound":
        await _bind(db, a, first)
    else:
        first.status = "active"
        await db.commit()
    await _check(db, wait_id)

    (done,) = await _waits(db, run_id)
    resumed = await _resume_runs(db, run_id)
    assert (done.status, done.continuation, len(resumed), len(launched)) == (
        "released",
        "resumed",
        1,
        1,
    )


async def test_two_actions_of_one_resource_keep_both_scopes(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """S02: two actions of one resource ask for different scopes. The wait keeps both, and
    a connection with only one of them does not resume the run."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id, "workspace")
    basic = await _credential(db, values={"token": "sample", "scope": "basic"})
    await _bind(db, tool, basic)
    asked = _step_up(
        tool, basic, {"list_page": "basic read:page", "list_space": "basic read:space"}
    )
    await _pause(chat, workspace=asked)
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    (recorded,) = await _waits(db, run_id)
    assert _scopes(recorded.requirements) == {"basic", "read:page", "read:space"}
    assert {name for item in recorded.requirements for name in item["tool_names"]} == {
        "list_page",
        "list_space",
    }

    await _rebind(
        db, tool, await _credential(db, values={"token": "sample", "scope": "basic read:page"})
    )
    await _check(db, wait_id)

    (held,) = await _waits(db, run_id)
    assert (held.status, await _resume_runs(db, run_id), launched) == ("waiting", [], [])
    assert "read:space" in _scopes(held.requirements)

    await _rebind(
        db,
        tool,
        await _credential(db, values={"token": "sample", "scope": "basic read:page read:space"}),
    )
    await _check(db, wait_id)

    (done,) = await _waits(db, run_id)
    assert (done.status, len(await _resume_runs(db, run_id)), len(launched)) == ("released", 1, 1)


async def test_a_reconnect_with_a_narrower_scope_does_not_resume(
    web_chat: PausedChat, launched: list[UUID]
) -> None:
    """S02: the run asked for ``read write``. The credential is marked for reconnection, then
    comes back with only ``read``: the step-up still holds the resume."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id, "calendar")
    narrow = await _credential(db, values={"token": "sample", "scope": "read"})
    await _bind(db, tool, narrow)
    await _pause(chat, calendar=_step_up(tool, narrow, {"calendar": "read write"}))
    run_id = chat.run.id
    wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    narrow.status = "auth_needed"
    await db.commit()
    await _check(db, wait_id)
    assert (await _waits(db, run_id))[0].status == "waiting"

    narrow.status = "active"
    await db.commit()
    await _check(db, wait_id)

    (held,) = await _waits(db, run_id)
    assert (held.status, await _resume_runs(db, run_id), launched) == ("waiting", [], [])

    await _rebind(
        db, tool, await _credential(db, values={"token": "sample", "scope": "read write"})
    )
    await _check(db, wait_id)

    (done,) = await _waits(db, run_id)
    assert (done.status, len(await _resume_runs(db, run_id)), len(launched)) == ("released", 1, 1)


@pytest.mark.parametrize("when", ["before", "during", "after"])
async def test_an_existing_key_connected_around_the_recording_resumes_once(
    web_chat: PausedChat, launched: list[UUID], monkeypatch: pytest.MonkeyPatch, when: str
) -> None:
    """S05, 3-A1: another tab connects a key saved long before the run, right before the
    wait is saved (its check request finds no wait), while it is saved (the recording does
    not see the connection yet) or right after. The server resumes the run once, with no
    check from the card."""
    chat, db = web_chat, web_chat.db
    tool = await _tool(db, chat.conversation.id)
    key = await _credential(db)
    started = utc_now_naive() - timedelta(minutes=1)
    key.updated_at = started - timedelta(minutes=1)
    chat.run.started_at = started
    await db.commit()
    await _pause(chat, guard=_auth(tool))
    run_id = chat.run.id

    async def connect() -> None:
        await _bind(db, tool, key)
        await request_checks_after_change(
            db,
            tenant_id=chat.context.tenant_id,
            credential_id=key.id,
            user_id=chat.context.user_id,
            org_id=chat.context.org_id,
        )

    async def not_seen_yet(*_args: object, **_kwargs: object) -> bool:
        return False

    if when != "after":
        await connect()
    with monkeypatch.context() as recording:
        if when == "during":
            recording.setattr(opening, "changed_since_start", not_seen_yet)
        wait_id = await record_checkpoint_wait(run_id, chat.context)
    assert wait_id is not None
    if when == "after":
        await connect()

    for _ in range(3):
        await _tick()

    (done,) = await _waits(db, run_id)
    resumed = await _resume_runs(db, run_id)
    assert (done.status, done.continuation, len(resumed), len(launched)) == (
        "released",
        "resumed",
        1,
        1,
    )
    assert done.continuation_run_id == resumed[0].id
    assert (resumed[0].metadata_json or {})["resumed_interrupt_ids"] == [
        slot["interrupt_id"] for slot in done.slots or ()
    ]
