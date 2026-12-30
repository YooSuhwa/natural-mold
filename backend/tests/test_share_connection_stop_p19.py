"""Public shared record, card on (5-A3): a request the user approved whose resume run then
stopped for a connection, and the record leaves that run's trace out (it is linked to no
message). The record still ends with the sharedRecord line while a checkpoint wait is
active, and without one (the card alone, or after the wait expired) while that run, the
conversation's latest, stays interrupted with the connection asked in its own trace."""

from __future__ import annotations

import json
import uuid
from collections.abc import Awaitable, Callable, Sequence
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from httpx import AsyncClient
from langchain_core.messages import ToolMessage
from sqlalchemy import func, select

from app.agent_runtime.langgraph_event_projection import project_wire_event
from app.agent_runtime.mcp_auth_context import McpAuthContext, auth_error_result
from app.agent_runtime.mcp_auth_errors import McpAuthError
from app.agent_runtime.protocol_events import (
    canonical_input_requested_events,
    stored_protocol_event,
)
from app.agent_runtime.protocol_persistence import persistable_wire_protocol_event
from app.agent_runtime.runtime.connection_guard_items import auth_interrupt_of, bundle
from app.config import settings
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.share_link import ShareLink
from app.models.tool_connection_wait import ACTIVE, ToolConnectionWait
from app.schemas.conversation import MessageResponse
from app.services import trace_storage
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent

pytestmark = pytest.mark.usefixtures("share_saver")

CREDENTIAL = "cred-notion-private"
SERVER_ID = "5d1f0c2e-8f4b-4a57-9c3e-2b6a7d9e1f40"
APPROVAL = {
    "action_requests": [{"name": "notion_search", "args": {"query": "plan"}}],
    "review_configs": [{"action_name": "notion_search", "allowed_decisions": ["approve"]}],
}


async def _record(
    client: AsyncClient, token: str, messages: Sequence[MessageResponse] = ()
) -> tuple[dict[str, Any], str]:
    """The record as published now, without the time of publication: runs after the last
    publication are not part of it, and publishing again moves nothing but that time."""
    async with TestSession() as db:
        link = (await db.scalars(select(ShareLink).where(ShareLink.share_token == token))).one()
    published = await client.put(f"/api/conversations/{link.conversation_id}/share")
    assert published.status_code == 200, published.text
    with patch(
        "app.routers.shares.chat_service.list_messages_from_checkpointer",
        new=AsyncMock(return_value=list(messages)),
    ):
        response = await client.get(f"/api/shares/{token}")
    assert response.status_code == 200, response.text
    view = {**response.json(), "shared_at": None}
    return view, json.dumps(view, ensure_ascii=False)


def _run(conversation: Conversation, status: str, source: str, **values: Any) -> ConversationRun:
    return ConversationRun(
        conversation_id=conversation.id,
        agent_id=conversation.agent_id,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        status=status,
        source=source,
        **values,
    )


async def _approved_then_stopped(conversation_id: uuid.UUID) -> uuid.UUID:
    """The chat run interrupted for an approval, and its resume run interrupted for a
    connection; neither run keeps a connection in its metadata."""
    start = utc_now_naive() - timedelta(minutes=1)
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        approval = _run(conversation, "interrupted", "chat", created_at=start)
        db.add(approval)
        await db.flush()
        resume = _run(
            conversation,
            "interrupted",
            "resume",
            parent_run_id=approval.id,
            created_at=start + timedelta(seconds=1),
        )
        db.add(resume)
        await db.commit()
        return resume.id


async def _checkpoint_wait(conversation_id: uuid.UUID, run_id: uuid.UUID) -> uuid.UUID:
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        wait = ToolConnectionWait(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            conversation_id=conversation_id,
            agent_id=conversation.agent_id,
            user_id=TEST_USER_ID,
            target_kind="checkpoint",
            source_run_id=run_id,
            slots=[{"interrupt_id": "auth-1", "auth_request_id": None, "attempt": 1}],
            requirements=[
                {
                    "version": 1,
                    "reason": "expired",
                    "phase": "in_run",
                    "required": True,
                    "resource": {"type": "mcp_server", "id": str(uuid.uuid4()), "name": "Notion"},
                    "tool_names": ["notion_search"],
                    "fixable_by": "me",
                    "subject_user_id": str(TEST_USER_ID),
                    "connect": {"kind": "oauth", "credential_id": CREDENTIAL},
                }
            ],
            status="waiting",
        )
        db.add(wait)
        await db.commit()
        return wait.id


async def _set_status(wait_id: uuid.UUID, status: str) -> None:
    async with TestSession() as db:
        wait = await db.get_one(ToolConnectionWait, wait_id)
        wait.status = status
        await db.commit()


async def _resumed(wait_id: uuid.UUID, run_id: uuid.UUID) -> None:
    """The server resumed the run after the connection: the wait is released and the
    resume run that followed completed."""
    async with TestSession() as db:
        wait = await db.get_one(ToolConnectionWait, wait_id)
        stopped = await db.get_one(ConversationRun, run_id)
        conversation = await db.get_one(Conversation, wait.conversation_id)
        later = _run(
            conversation,
            "completed",
            "resume",
            parent_run_id=run_id,
            created_at=stopped.created_at + timedelta(seconds=1),
        )
        db.add(later)
        await db.flush()
        wait.status, wait.continuation, wait.continuation_run_id = "released", "resumed", later.id
        await db.commit()


@pytest.mark.parametrize("enabled", [True, False])
async def test_a_request_stopped_in_its_resume_run_ends_the_record_while_its_wait_is_active(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    """Read for each request though the share cache keeps the snapshot of the unmoved
    checkpoint, with booleans only; the resume that follows the wait clears it; with the
    card off the record reads as before."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", enabled)
    conversation_id = await seed_conversation_with_agent()
    created = await client.post(f"/api/conversations/{conversation_id}/share")
    token = created.json()["share_token"]

    before, before_text = await _record(client, token)
    run_id = await _approved_then_stopped(conversation_id)
    interrupted, _ = await _record(client, token)
    wait_id = await _checkpoint_wait(conversation_id, run_id)
    held: list[tuple[dict[str, Any], str]] = []
    for status in ACTIVE:
        await _set_status(wait_id, status)
        held.append(await _record(client, token))
    await _resumed(wait_id, run_id)
    went_on, _ = await _record(client, token)

    views = [before, interrupted, *(view for view, _ in held), went_on]
    flags = [(view["connection_stop_notice"], view["connection_stopped"]) for view in views]
    if enabled:
        assert flags == [(True, False), (True, False), *[(True, True)] * len(ACTIVE), (True, False)]
    else:
        assert flags == [(False, False)] * len(views)
        assert {text for _, text in held} == {before_text}
    for view, text in held:
        assert set(view) == set(before)
        for private in ("Notion", CREDENTIAL, str(wait_id), str(run_id), str(TEST_USER_ID)):
            assert private not in text


async def _pre_call() -> dict[str, Any]:
    """What the guard asks when its check before the call finds the connection expired."""
    asked = bundle(
        [
            (
                "expired",
                {
                    "resource_type": "mcp_server",
                    "resource_id": SERVER_ID,
                    "resource_name": "Notion",
                    "tool_names": ["notion_search"],
                    "credential_id": CREDENTIAL,
                    "fixable_by": "me",
                    "connect": {"kind": "oauth"},
                    "definition_key": "mcp_oauth2",
                },
            )
        ]
    )
    assert asked is not None
    return {**asked, "attempt": 1}


async def _after_401() -> dict[str, Any]:
    """What the guard asks after the server answered the call with 401: the call's
    ``mcp_auth_error`` artifact, bundled."""
    context = McpAuthContext.from_config(
        {
            "mcp_server_url": "https://notion.example.test/mcp",
            "mcp_server_name": "Notion",
            "mcp_server_id": SERVER_ID,
            "credential_id": CREDENTIAL,
        }
    )
    assert context is not None
    content, artifact = await auth_error_result(
        McpAuthError("auth_required", 401), context, "notion_search"
    )
    result = ToolMessage(
        content, tool_call_id="call-1", name="notion_search", status="error", artifact=artifact
    )
    failed = auth_interrupt_of(result)
    assert failed is not None
    asked = bundle((failed["reason"], item) for item in failed["items"])
    assert asked is not None
    return {**asked, "attempt": 1}


def _stream(
    run_id: uuid.UUID, conversation_id: uuid.UUID, value: dict[str, Any]
) -> list[dict[str, Any]]:
    """What the run's stream persists when it stops on ``value``: the state event, then its
    canonical ``input.requested``."""
    state = stored_protocol_event(
        run_id=str(run_id),
        thread_id=str(conversation_id),
        seq=1,
        method="values",
        data={"__interrupt__": [{"id": uuid.uuid4().hex, "value": value, "ns": []}]},
    )
    events = [state, *canonical_input_requested_events(state, first_seq=2)]
    return [
        persistable_wire_protocol_event(project_wire_event(event, next_seq=event["seq"]))
        for event in events
    ]


async def _interrupted(
    conversation_id: uuid.UUID,
    source: str,
    value: dict[str, Any],
    at: datetime,
    *,
    parent: uuid.UUID | None = None,
    linked: Sequence[str] = (),
) -> uuid.UUID:
    """A run interrupted on ``value``, with the trace its stream stored under its id."""
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        run = _run(conversation, "interrupted", source, parent_run_id=parent, created_at=at)
        db.add(run)
        await db.flush()
        await trace_storage.append_events(
            db,
            conversation_id=conversation_id,
            assistant_msg_id=str(run.id),
            events_chunk=_stream(run.id, conversation_id, value),
        )
        await trace_storage.finalize_turn(
            db,
            assistant_msg_id=str(run.id),
            raw_msg_ids=list(linked),
            conversation_id=conversation_id,
        )
        await db.commit()
        return run.id


async def _went_on(conversation_id: uuid.UUID, parent: uuid.UUID, at: datetime) -> None:
    async with TestSession() as db:
        conversation = await db.get_one(Conversation, conversation_id)
        db.add(_run(conversation, "completed", "resume", parent_run_id=parent, created_at=at))
        await db.commit()


@pytest.mark.parametrize("asked", [_pre_call, _after_401])
@pytest.mark.parametrize("enabled", [True, False])
async def test_a_request_stopped_in_its_resume_run_ends_the_record_without_a_wait(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    enabled: bool,
    asked: Callable[[], Awaitable[dict[str, Any]]],
) -> None:
    """The card alone makes no wait: the latest run's own trace asks for the connection
    (before the call or after the server's 401), and so it does after a wait expired. Its
    resume that stops for an approval only, and a completed run after that, clear it. With
    the card off the record reads as before."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", enabled)
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    monkeypatch.setattr(settings, "tool_connection_runtime_enabled", False)
    conversation_id = await seed_conversation_with_agent()
    created = await client.post(f"/api/conversations/{conversation_id}/share")
    token = created.json()["share_token"]
    start = utc_now_naive() - timedelta(minutes=1)

    records = [await _record(client, token)]
    approval = await _interrupted(conversation_id, "chat", APPROVAL, start)
    records.append(await _record(client, token))
    run_id = await _interrupted(
        conversation_id, "resume", await asked(), start + timedelta(seconds=1), parent=approval
    )
    records.append(await _record(client, token))
    async with TestSession() as db:
        assert await db.scalar(select(func.count(ToolConnectionWait.id))) == 0
    wait_id = await _checkpoint_wait(conversation_id, run_id)
    await _set_status(wait_id, "expired")
    records.append(await _record(client, token))
    again = await _interrupted(
        conversation_id, "resume", APPROVAL, start + timedelta(seconds=2), parent=run_id
    )
    records.append(await _record(client, token))
    await _went_on(conversation_id, again, start + timedelta(seconds=3))
    records.append(await _record(client, token))

    flags = [(view["connection_stop_notice"], view["connection_stopped"]) for view, _ in records]
    if enabled:
        assert flags == [
            (True, False),
            (True, False),
            (True, True),
            (True, True),
            (True, False),
            (True, False),
        ]
    else:
        assert flags == [(False, False)] * len(records)
        assert {text for _, text in records} == {records[0][1]}
    runs = (str(approval), str(run_id), str(again))
    private = ("Notion", CREDENTIAL, SERVER_ID, str(wait_id), *runs, str(TEST_USER_ID))
    for view, text in records:
        assert set(view) == set(records[0][0])
        assert [value for value in private if value in text] == []


@pytest.mark.parametrize("ended", ["failed", "stale", "canceled"])
async def test_a_run_that_asked_for_a_connection_and_then_ended_otherwise_clears_the_line(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch, ended: str
) -> None:
    """Only a run still stopped counts: once the run whose trace asked for the connection
    ended another way (failed with no connection kept, stale, canceled), the record ends
    as an ordinary record, though the trace still holds the question."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    conversation_id = await seed_conversation_with_agent()
    created = await client.post(f"/api/conversations/{conversation_id}/share")
    token = created.json()["share_token"]
    run_id = await _interrupted(conversation_id, "chat", await _pre_call(), utc_now_naive())
    stopped, _ = await _record(client, token)
    async with TestSession() as db:
        run = await db.get_one(ConversationRun, run_id)
        run.status = ended
        await db.commit()
    after, _ = await _record(client, token)

    assert (stopped["connection_stopped"], after["connection_stopped"]) == (True, False)
    assert after["connection_stop_notice"] is True


async def test_a_first_run_stopped_in_its_run_changes_only_the_flags_of_its_record(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The run's trace is linked to its answer, so the record shows it (the page puts the
    line under that turn, once); the flag says the same, and nothing else changes."""
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    conversation_id = await seed_conversation_with_agent()
    created = await client.post(f"/api/conversations/{conversation_id}/share")
    token = created.json()["share_token"]
    answer = uuid.uuid4()
    run_id = await _interrupted(
        conversation_id, "chat", await _pre_call(), utc_now_naive(), linked=[str(answer)]
    )
    messages = [
        MessageResponse(
            id=answer,
            conversation_id=conversation_id,
            role="assistant",
            content="",
            created_at=utc_now_naive(),
        )
    ]

    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    off, _ = await _record(client, token, messages)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    on, _ = await _record(client, token, messages)

    assert [trace["assistant_msg_id"] for trace in on["traces"]] == [str(run_id)]
    assert (on["connection_stop_notice"], on["connection_stopped"]) == (True, True)
    assert {**on, "connection_stop_notice": False, "connection_stopped": False} == off


@pytest.mark.parametrize("asked", [_pre_call, _after_401])
async def test_a_shared_trace_names_only_the_resource_and_reason_of_its_connection_request(
    client: AsyncClient,
    monkeypatch: pytest.MonkeyPatch,
    asked: Callable[[], Awaitable[dict[str, Any]]],
) -> None:
    """Public share traces carry the resource's type and name and who can fix it (and an
    item's own reason); the ids, tool names and connection details of the request do not
    reach the record."""
    monkeypatch.setattr(settings, "tool_connection_wait_enabled", False)
    conversation_id = await seed_conversation_with_agent()
    created = await client.post(f"/api/conversations/{conversation_id}/share")
    token = created.json()["share_token"]
    answer = uuid.uuid4()
    await _interrupted(
        conversation_id, "chat", await asked(), utc_now_naive(), linked=[str(answer)]
    )
    messages = [
        MessageResponse(
            id=answer,
            conversation_id=conversation_id,
            role="assistant",
            content="",
            created_at=utc_now_naive(),
        )
    ]

    record, text = await _record(client, token, messages)

    [trace] = record["traces"]
    requested = [
        (event.get("params") or event)["data"]["payload"]
        for event in trace["events"]
        if event.get("method") == "input.requested"
    ]
    assert [payload["type"] for payload in requested] == ["auth_required"]
    assert requested[0]["items"] == [
        {"resource_type": "mcp_server", "resource_name": "Notion", "fixable_by": "me"}
    ]
    for kept_out in (SERVER_ID, CREDENTIAL, "mcp_oauth2", "notion_search", '"connect"'):
        assert kept_out not in text
