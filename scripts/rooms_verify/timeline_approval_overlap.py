"""S15. Compete a native clock approval with expiry, then revoke the ability to resume."""

# ruff: noqa: S101 -- these assertions define the native-worker acceptance criteria.
from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.checkpointer import get_checkpointer
from app.agent_runtime.e2e_scripted_model import (
    HITL_REJECTED_ACK_CONTENT,
    ROOM_CLOCK_APPROVAL_FINAL,
)
from app.approvals.inbox import expire_due
from app.models.room import Room
from langchain_core.messages import AIMessage, ToolMessage
from room_http import checked, revoke
from sqlalchemy import select, text
from timeline_answer import observe_protected_worker
from timeline_client import post
from timeline_clock_agent import create_clock_agent
from timeline_command_races import _WAITERS
from work_approval import (
    APPROVE,
    PAUSED,
    PHYSICAL,
    _clock,
    _observe,
    _path,
    _rows,
    _unschedulable,
    _visible,
    _wait,
)
from work_approval_access import permission

if TYPE_CHECKING:
    import httpx
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


_CLOCK = "E2E_ROOM_CLOCK_APPROVAL"
_CLOCK_CALLS = """
    SELECT t.run_id, t.status FROM room_requests q
    JOIN room_assignments a ON a.request_id=q.id
    JOIN room_assignment_runs l ON l.assignment_id=a.id
    JOIN conversation_run_tool_receipts t ON t.run_id=l.run_id AND t.tool_name='current_datetime'
    WHERE q.room_id=:room AND q.message_id=:message
"""


async def _pending(
    fx: WorkFixture, requester: httpx.AsyncClient, agent: UUID
) -> tuple[UUID, dict[str, Any]]:
    sent = await post(requester, fx.room_id, _CLOCK, recipient_ids=(agent,))
    msg = UUID(sent["messageId"])
    wait = await observe_protected_worker(fx, msg, 1, _wait(fx, msg, agent))
    assert sent["assignmentIds"] == [str(wait["assignment"])]
    assert [a["allowed_decisions"] for a in wait["actions"]] == [["approve", "reject"]]
    return msg, wait


async def _decide(
    fx: WorkFixture, requester: httpx.AsyncClient, accept: dict, expire: dict
) -> None:
    # Keep both live decision transactions in progress before letting either obtain its turn.
    async with asyncio.TaskGroup() as writers, fx.db("manager") as blocker:
        row = await blocker.scalar(select(Room.id).where(Room.id == fx.room_id).with_for_update())
        assert row == fx.room_id
        await _clock(fx, expire)
        approval = writers.create_task(checked(requester, "POST", _path(accept), 200, json=APPROVE))
        expiry = writers.create_task(expire_due())
        async with asyncio.timeout(15):
            while True:
                if approval.done() or expiry.done():
                    raise AssertionError("A decision returned before both workers reached the Room")
                await blocker.execute(text("SELECT pg_stat_clear_snapshot()"))
                if (await blocker.scalar(text(_WAITERS)) or 0) >= 2:
                    break
                await asyncio.sleep(0.04)


async def _completed(fx: WorkFixture, msg: UUID, wait: dict, *, expired: bool) -> dict[str, Any]:
    parent, child = await observe_protected_worker(
        fx,
        msg,
        2,
        _observe(
            fx,
            PHYSICAL,
            msg,
            "the native clock decision to complete",
            lambda r: len(r) == 2 and r[1]["observed_status"] == "completed",
        ),
    )
    (record,) = await _rows(fx, PAUSED, msg)
    assert record["approval"] == wait["approval"]
    assert record["decision_no"] == 1
    assert (record["status"], record["channel"], record["decisions"]) == (
        ("expired", "expiry", ["reject"]) if expired else ("approved", "inbox", ["approve"])
    )
    assert parent["status"] == "interrupted"
    assert parent["run_id"] == wait["run_id"]
    assert record["resumed_run_id"] == child["run_id"]
    assert child["parent_run_id"] == parent["run_id"]
    assert parent["assignment"] == child["assignment"] == wait["assignment"]
    assert parent["conversation_id"] == child["conversation_id"] == wait["conversation_id"]
    assert child["input_source"] == child["source"] == "resume"
    assert child["status"] == "completed"
    assert child["command_cleared"]
    assert child["worker_instance_id"]
    expected_calls = [] if expired else [{"run_id": child["run_id"], "status": "completed"}]
    assert await _rows(fx, _CLOCK_CALLS, msg) == expected_calls

    saver = get_checkpointer()
    saved = await run_checkpoint(
        child["conversation_id"], child["run_id"], saver=saver, tenant_id=fx.tenant_id
    )
    assert saved
    messages = await checkpoint_messages(saver, saved)
    (result,) = [m for m in messages if isinstance(m, ToolMessage) and m.name == "current_datetime"]
    assert result.status == ("error" if expired else "success")
    assert isinstance(messages[-1], AIMessage)
    assert messages[-1].content == (
        HITL_REJECTED_ACK_CONTENT if expired else ROOM_CLOCK_APPROVAL_FINAL
    )
    return child


async def _retired(fx: WorkFixture, stack: TimelineStack, *, requester_revoked: bool) -> None:
    fx = await fx.sibling_room()
    agent = await create_clock_agent(fx)
    other = replace(fx, api_base=stack.api_bases[1])
    async with fx.client("manager") as manager, other.client("requester") as requester:
        msg, wait = await _pending(fx, requester, agent)
        if requester_revoked:
            await revoke(manager, fx.room_grant_id)
            await permission(fx, "can_view", f"room:{fx.room_id}", False)
            assert str(wait["approval"]) not in await _visible(requester)
            await checked(requester, "POST", _path(wait), 404, json=APPROVE)
        else:
            # This live pause originally permitted rejection. Drop that permission before expiry.
            only_approve = [
                {
                    "type": "human_in_the_loop",
                    "params": {
                        "interrupt_on": {"current_datetime": {"allowed_decisions": ["approve"]}}
                    },
                }
            ]
            updated = await checked(
                manager,
                "PUT",
                f"/api/agents/{agent}",
                200,
                json={"middleware_configs": only_approve},
            )
            assert updated.json()["middleware_configs"] == only_approve
        await _unschedulable(fx, wait, msg, revoked=True)
        assert not await _rows(fx, _CLOCK_CALLS, msg)
        if not requester_revoked:
            # A new task sees the current agent configuration; the protected clock is never offered.
            submitted = await post(requester, fx.room_id, _CLOCK, recipient_ids=(agent,))
            fresh = UUID(submitted["messageId"])
            (run,) = await _observe(
                fx,
                PHYSICAL,
                fresh,
                "the unsupported clock configuration to finish without a tool",
                lambda rs: len(rs) == 1 and rs[0]["observed_status"] == "completed",
            )
            assert run["worker_instance_id"]
            assert run["parent_run_id"] is None
            assert not await _rows(fx, PAUSED, fresh)
            assert not await _rows(fx, _CLOCK_CALLS, fresh)
            saver = get_checkpointer()
            saved = await run_checkpoint(
                run["conversation_id"], run["run_id"], saver=saver, tenant_id=fx.tenant_id
            )
            assert saved
            messages = await checkpoint_messages(saver, saved)
            assert isinstance(messages[-1], AIMessage)
            assert messages[-1].content == "E2E room clock tool unavailable."


async def verify_approval_overlap(fx: WorkFixture, stack: TimelineStack) -> dict:
    agent = await create_clock_agent(fx)
    peer = replace(fx, api_base=stack.api_bases[1])
    async with fx.client("requester") as local, peer.client("requester") as remote:
        first_msg, first = await _pending(fx, local, agent)
        second_msg, second = await _pending(fx, remote, agent)
        assert all(
            first[k] != second[k]
            for k in ("assignment", "task_id", "approval", "conversation_id", "run_id")
        )
        visible = await _visible(remote)
        assert {str(first["approval"]), str(second["approval"])}.issubset(visible)
        await _decide(fx, remote, first, second)
        await checked(local, "POST", _path(first), 409, json=APPROVE)
        await checked(local, "POST", _path(second), 409, json=APPROVE)
        children = await asyncio.gather(
            _completed(fx, first_msg, first, expired=False),
            _completed(fx, second_msg, second, expired=True),
        )
        early, late = sorted(children, key=lambda child: child["started_at"])
        assert early["completed_at"] <= late["started_at"], "Two resumed runs overlapped"
    await _retired(fx, stack, requester_revoked=True)
    await _retired(fx, stack, requester_revoked=False)
    return {
        "distinct_simultaneous_waits": 2,
        "concurrent_decisions": 2,
        "single_linked_resumes": {"approved": 1, "expired_rejection": 1},
        "actual_tool_executions": {"approved": 1, "expired_rejection": 0},
        "overlapping_resumes": 0,
        "crossed_decisions": 0,
        "repeated_decision_http_statuses": [409, 409],
        "revoked_requester": {"decision_status": 404, "resumes": 0},
        "reject_permission_removed": {"resumes": 0, "fresh_clock_offered": False},
        "expiry_driver": "scoped pending deadline followed by production expiry sweep",
    }
