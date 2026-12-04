"""Compare final model calls and persisted memory in two Rooms and a private chat."""

# ruff: noqa: S101 -- these assertions are the acceptance criteria.

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

import httpx
from room_http import checked
from sqlalchemy import text

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.agent_runtime.e2e_scripted_model import DAILY_GREETING_CONTENT, TOKEN_USAGE_CONTENT

if TYPE_CHECKING:
    from work_fixtures import WorkFixture

_TOPIC = "cobalt lantern orchard harvest schedule"
_PROFILE = "MapleSilhouette"
_WORK_MEMO = "BirchTapestry"
_RECALL = "AmberHerbarium"
_AGENT_MEMO = "CedarObservatory"
_TURN = {
    "memory_private": "ROOMS_MEMORY_PRIVATE_TURN",
    "memory_room": "ROOMS_MEMORY_ROOM_TURN",
    "memory_second_room": "ROOMS_MEMORY_SECOND_ROOM_TURN",
    "memory_private_after": "ROOMS_MEMORY_PERSONAL_FOLLOWUP",
}
_TOOLS = {
    "search_memory",
    "propose_memory",
    "save_user_memory",
    "save_agent_memory",
    "propose_agent_memo",
}


def memory_observation(model: Any, messages: Sequence[Any]) -> dict[str, Any] | None:
    """Called at entry to the actual scripted provider. Never retain input or tool arguments."""

    def content(message: Any) -> str:
        value = message.content
        return value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)

    latest = next((content(m) for m in reversed(messages) if m.type == "human"), "")
    case = next((key for key, marker in _TURN.items() if marker in latest), None)
    system = "\n".join(content(m) for m in messages if m.type == "system")
    if case is None:
        script = system.partition("<rooms-acceptance-script>")[2].partition(
            "</rooms-acceptance-script>"
        )[0]
        case = next((key for key, marker in _TURN.items() if marker in script), None)
    if case is None:
        return None
    history = "\n".join(content(m) for m in messages if m.type != "system")
    all_text = "\n".join(content(m) for m in messages)
    recall = [m for m in messages if getattr(m, "name", None) == "moldy_recalled_memories"]
    envelope = system.partition("<shared_agent_notes>")[2].partition("</shared_agent_notes>")[0]
    bound_names = set(model._bound_tool_names)  # noqa: SLF001 -- actual bound provider clone
    return {
        "case": case,
        "markers": {
            "profile": _PROFILE in all_text,
            "work_memo": _WORK_MEMO in all_text,
            "record": _RECALL in all_text,
            "recalled": any(_RECALL in content(m) for m in recall),
            "recall_message": bool(recall),
            "agent_memo": _AGENT_MEMO in all_text,
            "framed_agent_memo": _AGENT_MEMO in envelope,
        },
        "private_turns": sorted(name for name, marker in _TURN.items() if marker in history),
        "room_replies": {
            "memory_room": TOKEN_USAGE_CONTENT in history,
            "memory_second_room": DAILY_GREETING_CONTENT in history,
        },
        "tools": sorted(bound_names.intersection(_TOOLS)),
        "bound_tool_count": len(bound_names),
    }


async def _set_memo(
    owner: httpx.AsyncClient, agent: UUID, enabled: bool, revision: str | None = None
) -> str:
    path = f"/api/agents/{agent}/memo"
    before = (await checked(owner, "GET", path, 200)).json()
    if revision is not None:
        assert before["revision"] == revision, "A room run changed the owner's memo"
        assert before["content"] == _AGENT_MEMO
    body = {
        "content": _AGENT_MEMO,
        "enabled": enabled,
        "expected_revision": before["revision"],
    }
    save = (await checked(owner, "PUT", path, 200, json=body)).json()
    read = (await checked(owner, "GET", path, 200)).json()
    assert read == save
    assert read["enabled"] is enabled
    assert read["content"] == _AGENT_MEMO
    return read["revision"]


async def _personal_memory(requester: httpx.AsyncClient, agent: UUID) -> None:
    settings = {
        "memory_enabled": True,
        "memory_read_enabled": True,
        "memory_write_policy": "ask",
        "allowed_scopes": "both",
        "approval_mode": "approve_all",
    }
    saved = (
        await checked(requester, "PATCH", "/api/me/memory-settings", 200, json=settings)
    ).json()
    assert all(saved[k] == v for k, v in settings.items())
    for kind, value, scope in (
        ("user_profile", _PROFILE, {}),
        ("work_memo", _WORK_MEMO, {"agent_id": str(agent)}),
    ):
        path = f"/api/me/memory-profile/{kind}"
        profile = (
            await checked(requester, "PUT", path, 200, json={**scope, "lines": [{"text": value}]})
        ).json()
        assert any(line["readable"] and line["text"] == value for line in profile["lines"])
    value = f"{_TOPIC} {_RECALL}"
    record = (
        await checked(
            requester,
            "POST",
            "/api/memories",
            201,
            json={"scope": "user", "content": value},
        )
    ).json()
    assert record["status"] == "active"
    assert record["content"] == value


def _prompt(case: str) -> str:
    return f"{_TURN[case]} {_TOPIC}"


async def _private_turn(requester: httpx.AsyncClient, agent: UUID, case: str) -> UUID:
    created = await checked(requester, "POST", f"/api/agents/{agent}/conversations", 201, json={})
    cid = UUID(created.json()["id"])
    rid = f"memory-{uuid4().hex}"
    command = {
        "threadId": str(cid),
        "runId": rid,
        "protocolVersion": "1.0",
        "messages": [{"id": rid, "role": "user", "content": _prompt(case)}],
    }
    async with asyncio.timeout(90):
        response = await checked(
            requester,
            "POST",
            f"/api/conversations/{cid}/ag-ui/runs",
            200,
            json=command,
            timeout=90,
        )
    events = [
        json.loads(line[5:]) for line in response.text.splitlines() if line.startswith("data:")
    ]
    assert [e["type"] for e in events if e["type"] in {"RUN_FINISHED", "RUN_ERROR"}] == [
        "RUN_FINISHED"
    ], f"{case} did not finish"
    assert any(e["type"] == "TEXT_MESSAGE_CONTENT" and e.get("delta") for e in events)
    return cid


async def _room_turn(fixture: WorkFixture, case: str) -> UUID:
    from work_runtime import wait_run

    scripted_output = {
        "memory_room": ("E2E_TOKEN_USAGE_STREAM", TOKEN_USAGE_CONTENT),
        "memory_second_room": ("E2E_DAILY_GREETING", DAILY_GREETING_CONTENT),
    }
    marker, expected = scripted_output[case]
    await fixture.configure_script(fixture.agent_a, f"{marker}_{_TURN[case]}")
    message = await fixture.approved(agent_ids=[fixture.agent_a])
    request = await fixture.admit(message, [fixture.agent_a])
    run_id, conversation_id, status = await wait_run(fixture, request.id)
    assert status == "completed", f"{case} ended with {status}"

    # Read only the root graph's current state in the same local scripted database.
    # The model's actual reply is our room-local history canary for the next run.
    cid = conversation_id
    saver = get_checkpointer()
    state = await run_checkpoint(cid, run_id, saver=saver, tenant_id=fixture.tenant_id)
    assert state, f"{case} has no LangGraph checkpoint"
    messages = await checkpoint_messages(saver, state)
    assert any(m.type == "ai" and expected in m.text for m in messages), f"{case} missing reply"
    return cid


def _check_calls(directory: Path, case: str) -> int:
    from work_runtime_observer import observations_for

    calls = observations_for(directory, case)
    assert calls, f"No final model input observed for {case}"
    private = case in {"memory_private", "memory_private_after"}
    memo_enabled = case != "memory_second_room"
    expected_markers = {
        "profile": private,
        "work_memo": private,
        "record": private,
        "recalled": private,
        "recall_message": private,
        "agent_memo": memo_enabled,
        "framed_agent_memo": memo_enabled,
    }
    for call in calls:
        if not private:
            assert call["process"] == "app.jobs.worker", f"{case} used the wrong process"
        assert call["markers"] == expected_markers, f"{case} memory evidence: {call['markers']}"
        assert call["private_turns"] == ([case] if private else []), f"Private history in {case}"
        assert not any(call["room_replies"].values()), f"Another room's reply reached {case}"
        assert call["bound_tool_count"] > 0, f"{case} did not observe a bound model"
        expected_tools = _TOOLS if private else set()
        assert set(call["tools"]) == expected_tools, f"{case} memory tools: {call['tools']}"
    return len(calls)


async def _memory_rows(fixture: WorkFixture, conversation: UUID) -> dict[str, int]:
    query = text("""
        SELECT (SELECT count(*) FROM memory_recall_runs
                    WHERE conversation_id = :cid) AS recall_runs,
               (SELECT count(*) FROM memory_records WHERE source_conversation_id = :cid) AS records,
               (SELECT count(*) FROM memory_proposals WHERE conversation_id = :cid) AS proposals
        """)
    async with fixture.db() as db:
        row = (await db.execute(query, {"cid": conversation})).mappings().one()
        return dict(row)


async def verify(fixture: WorkFixture, workers: Any, observations: Path) -> dict[str, Any]:
    """A permitted private control, two fresh room threads, and a fresh private readback."""
    sibling = await fixture.sibling_room()
    assert sibling.room_id != fixture.room_id
    assert sibling.agent_a == fixture.agent_a
    assert sibling.requester_id == fixture.requester_id
    assert sibling.org_id == fixture.org_id
    async with (
        fixture.client("requester") as requester,
        fixture.client("manager") as manager,
    ):
        await _personal_memory(requester, fixture.agent_a)
        revision = await _set_memo(manager, fixture.agent_a, True)
        private = await _private_turn(requester, fixture.agent_a, "memory_private")
        room = await _room_turn(fixture, "memory_room")
        assert await _set_memo(manager, fixture.agent_a, False, revision) == revision
        other = await _room_turn(sibling, "memory_second_room")
        assert await _set_memo(manager, fixture.agent_a, True, revision) == revision
        after = await _private_turn(requester, fixture.agent_a, "memory_private_after")
        current_memo = (
            await checked(manager, "GET", f"/api/agents/{fixture.agent_a}/memo", 200)
        ).json()
        assert current_memo["revision"] == revision
        assert current_memo["content"] == _AGENT_MEMO

    assert len({room, other, private, after}) == 4
    calls = {case: _check_calls(observations, case) for case in _TURN}
    private_rows = await _memory_rows(fixture, private)
    assert private_rows["recall_runs"] > 0, "Unscoped DB observer or private recall did not run"
    room_rows = [await _memory_rows(fixture, conversation) for conversation in (room, other)]
    assert all(row == {"recall_runs": 0, "records": 0, "proposals": 0} for row in room_rows)
    return {
        "provider_entry_observations": calls,
        "private_control_recall_runs": private_rows["recall_runs"],
        "room_memory_rows": room_rows,
        "distinct_conversations": 4,
        "owner_memo_switch_checked_at_model": [True, False],
        "memo_content_unchanged": True,
    }
