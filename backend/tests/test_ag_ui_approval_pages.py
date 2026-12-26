"""A cold reader can replay a long turn and still check the live approval before delivery."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from httpx import AsyncClient

from app.agent_runtime.protocol_events import stored_protocol_event
from app.approvals import service
from app.models import ApprovalRequest
from app.services import ag_ui_read, trace_storage
from tests.test_ag_ui_pending_checkpoint import PausedChat, ask
from tests.test_ag_ui_pending_checkpoint import chat as chat
from tests.test_ag_ui_v1_read_recovery import _sign_in, _sse


async def _long_approval(chat: PausedChat, client: AsyncClient) -> ApprovalRequest:
    action = {
        "action_requests": [{"name": "send_notice", "args": {}, "tool_call_id": "notice"}],
        "review_configs": [
            {"action_name": "send_notice", "allowed_decisions": ["approve", "reject"]}
        ],
    }
    result = await chat.graph(review=ask(action)).ainvoke(
        {"answers": []}, chat.config(), durability="sync"
    )
    [slot] = result["__interrupt__"]
    await chat.set_reported_interrupt(slot.id)
    run = chat.run
    events = [
        stored_protocol_event(
            run_id=str(run.id),
            thread_id=str(run.conversation_id),
            seq=index,
            method="messages",
            data={"id": f"note-{index}", "type": "ai", "content": f"Note {index}"},
        )
        for index in range(1, 41)
    ]
    await trace_storage.append_events(
        chat.db,
        conversation_id=run.conversation_id,
        assistant_msg_id=str(run.id),
        events_chunk=[dict(event) for event in events],
    )
    await trace_storage.finalize_turn(chat.db, assistant_msg_id=str(run.id))
    [approval] = await service.record_pending(
        chat.db, run, [service.PendingInterrupt(slot.id, slot.value)], origin=service.RunOrigin()
    )
    await chat.db.commit()
    await _sign_in(client)
    return approval


async def test_pending_approval_matches_across_journal_pages_stream_and_snapshot(
    chat: PausedChat, raw_client: AsyncClient
) -> None:
    approval = await _long_approval(chat, raw_client)
    url = f"/api/conversations/{chat.conversation.id}/ag-ui"
    params = {"runId": str(chat.run.id)}
    response = await raw_client.get(f"{url}/stream", params=params)
    assert response.status_code == 200, response.text
    frames = _sse(response.text)
    assert frames[0]["event"]["type"] == "RUN_STARTED"
    assert [
        frame["event"]["delta"]
        for frame in frames
        if frame["event"]["type"] == "TEXT_MESSAGE_CONTENT"
    ] == [f"Note {index}" for index in range(1, 41)]
    last = frames[-1]["event"]
    assert last["type"] == "RUN_FINISHED"
    [prompt] = last["outcome"]["interrupts"]
    assert prompt["id"] == approval.interrupt_id and prompt["responseSchema"]
    assert prompt["reason"] == "moldy.tool_approval"
    [action] = prompt["metadata"]["moldy"]["action_requests"]
    assert action["name"] == "send_notice"
    assert datetime.fromisoformat(prompt["expiresAt"]) == service.aware(approval.expires_at)
    snapshot = await raw_client.get(f"{url}/snapshot", params=params)
    assert snapshot.status_code == 200, snapshot.text
    [saved] = snapshot.json()["interrupts"]
    assert saved["id"] == prompt["id"] and saved["metadata"] == prompt["metadata"]
    assert saved["responseSchema"] == prompt["responseSchema"]

    collected: list[dict[str, Any]] = []
    query = {**params, "limit": "20"}
    while True:
        response = await raw_client.get(f"{url}/events", params=query)
        assert response.status_code == 200, response.text
        page = response.json()
        collected.extend(page["frames"])
        if not page["hasMore"]:
            assert page["terminal"]
            break
        assert not page["terminal"] and page["cursor"] != query.get("after")
        assert len(collected) < len(frames)
        query["after"] = page["cursor"]
    assert collected == frames


async def test_expiry_between_the_last_read_and_delivery_requires_an_updated_snapshot(
    chat: PausedChat, raw_client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    approval = await _long_approval(chat, raw_client)
    original = ag_ui_read._Reader.check_delivery

    async def expire(reader: Any, frame: Any = None) -> None:
        if frame is None:
            assert reader.pending.actionable
            approval.expires_at = datetime.now(UTC) - timedelta(minutes=1)
            await chat.db.commit()
        await original(reader, frame)

    monkeypatch.setattr(ag_ui_read._Reader, "check_delivery", expire)
    response = await raw_client.get(
        f"/api/conversations/{chat.conversation.id}/ag-ui/events",
        params={"runId": str(chat.run.id), "limit": "256"},
    )
    assert response.status_code == 409, response.text
    assert response.json()["error"]["code"] == "AG_UI_SNAPSHOT_REQUIRED"
