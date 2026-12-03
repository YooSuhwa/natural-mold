"""S15. Use ordinary approval inbox clients, real checkpoints and the durable run worker."""

from __future__ import annotations

import asyncio
import os
from collections.abc import Callable
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any
from uuid import UUID

import httpx
from room_http import checked, revoke
from sqlalchemy import text
from work_runtime_observer import observations_for

from app.approvals.inbox import expire_due

if TYPE_CHECKING:
    from work_fixtures import WorkFixture


APPROVE = {"decisions": [{"type": "approve"}]}
PAUSED = """
    SELECT a.id AS assignment, a.status AS state, a.wait_reason, a.agent_id, a.task_id,
           p.id AS approval, p.status, p.interrupt_id, p.conversation_id, p.run_id,
           p.decision_no, p.channel, p.decisions, p.resumed_run_id,
           p.decider_user_id, p.subject_user_id, p.requester_user_id,
           r.status AS physical_status, link.observed_status, r.is_active, r.interrupt_id AS physical_interrupt,
           p.actions, p.source, r.worker_instance_id, r.owner_generation,
           EXISTS (
               SELECT 1 FROM checkpoint_writes w
               WHERE w.thread_id = p.conversation_id::text AND w.channel = '__interrupt__'
           ) AS durable_interrupt
    FROM room_requests q
    JOIN room_assignments a ON a.request_id = q.id
    JOIN room_assignment_runs link ON link.assignment_id = a.id
    JOIN approval_requests p ON p.room_assignment_id = a.id AND p.run_id = link.run_id
    JOIN conversation_runs r ON r.id = p.run_id AND r.conversation_id = p.conversation_id
    WHERE q.message_id = :message AND a.room_id = :room AND a.is_current
"""
PHYSICAL = """
    SELECT link.assignment_id AS assignment, r.id AS run_id, r.status, r.parent_run_id,
           r.conversation_id, r.source, r.run_source, c.source AS conversation_source,
           r.started_at, r.completed_at, r.owner_generation,
           r.worker_instance_id, link.input_id, link.observed_status, i.source AS input_source, q.message_id,
           i.input_payload::jsonb = '{}'::jsonb AS command_cleared,
           (SELECT count(*) FROM conversation_run_tool_receipts t WHERE t.run_id = r.id
              AND t.tool_name = 'resolve_relative_date' AND t.status = 'completed') AS reviewed_tools
    FROM room_requests q
    JOIN room_assignments a ON a.request_id = q.id
    JOIN room_execution_bindings b ON b.id = a.binding_id
    JOIN conversations c ON c.id = b.conversation_id
    JOIN conversation_runs r ON r.conversation_id = b.conversation_id
    LEFT JOIN room_assignment_runs link ON link.run_id = r.id
    LEFT JOIN conversation_run_inputs i ON i.id = link.input_id AND i.run_id = r.id
         AND i.conversation_id = r.conversation_id
    WHERE q.message_id = :message AND q.room_id = :room ORDER BY r.created_at, r.id
"""


async def _rows(fx: WorkFixture, sql: str, message: UUID) -> list[dict[str, Any]]:
    async with fx.db() as db:
        result = await db.execute(text(sql), {"message": message, "room": fx.room_id})
        return [dict(row) for row in result.mappings()]


async def _observe(
    fx: WorkFixture,
    sql: str,
    message: UUID,
    label: str,
    predicate: Callable[[list], bool],
) -> list[dict[str, Any]]:
    limit = monotonic() + 90
    while True:
        rows = await _rows(fx, sql, message)
        if predicate(rows):
            return rows
        if monotonic() >= limit:
            stages = await _rows(
                fx,
                """
                SELECT a.status AS assignment, a.wait_reason, d.status AS delivery,
                       r.status AS physical, p.status AS approval, count(*) AS rows
                FROM room_requests q
                JOIN room_assignments a ON a.request_id = q.id
                LEFT JOIN room_deliveries d ON d.assignment_id = a.id
                LEFT JOIN room_assignment_runs l ON l.assignment_id = a.id
                LEFT JOIN conversation_runs r ON r.id = l.run_id
                LEFT JOIN approval_requests p ON p.room_assignment_id = a.id AND p.run_id = r.id
                WHERE q.message_id = :message AND q.room_id = :room
                GROUP BY a.status, a.wait_reason, d.status, r.status, p.status
                """,
                message,
            )
            raise AssertionError(f"S15 timed out awaiting {label}; work states {stages}")
        await asyncio.sleep(0.3)


async def _admit(fx: WorkFixture, agent: UUID) -> UUID:
    message = await fx.approved(agent_ids=[agent])
    await fx.admit(message, [agent])
    return message


async def _wait(fx: WorkFixture, message: UUID, agent: UUID) -> dict[str, Any]:
    def is_paused(rows: list[dict]) -> bool:
        return (
            len(rows) == 1
            and rows[0]["state"] == "waiting"
            and rows[0]["wait_reason"] == "approval"
            and rows[0]["physical_status"] == "interrupted"
            and rows[0]["observed_status"] == "interrupted"
        )

    (row,) = await _observe(
        fx, PAUSED, message, "worker to release its slot at approval", is_paused
    )
    assert row["status"] == "pending" and row["decision_no"] == 0
    assert row["run_id"] and row["physical_interrupt"] == row["interrupt_id"]
    assert row["durable_interrupt"] and row["worker_instance_id"] and not row["is_active"]
    assert row["owner_generation"] > 0
    assert row["decider_user_id"] == row["subject_user_id"] == row["requester_user_id"]
    assert row["source"] == "room" and row["decider_user_id"] == fx.requester_id
    assert row["agent_id"] == agent
    return row


async def _clock(fx: WorkFixture, paused: dict[str, Any]) -> None:
    # Advance just this pending test request's clock. Leave the decision, checkpoint, wait,
    # assignment, queue and all physical runs to the application's expiry/worker services.
    async with fx.db() as db:
        result = await db.execute(
            text("""
                UPDATE approval_requests SET expires_at = clock_timestamp() - interval '1 second'
                WHERE id = :approval AND room_assignment_id = :assignment AND source = 'room'
                  AND tenant_id = :tenant AND decider_user_id = :user AND run_id = :run_id
                  AND interrupt_id = :interrupt_id AND status = 'pending' AND decision_no = 0
                  AND resumed_run_id IS NULL RETURNING id
            """),
            {**paused, "tenant": fx.tenant_id, "user": fx.requester_id},
        )
        assert result.scalar_one() == paused["approval"]


def _path(paused: dict[str, Any]) -> str:
    return f"/api/approvals/{paused['approval']}/decision"


async def _visible(client: httpx.AsyncClient, status: str = "pending") -> dict[str, dict]:
    response = await checked(client, "GET", "/api/approvals", 200, params={"status": status})
    return {item["id"]: item for item in response.json()["items"]}


async def _projection(fx: WorkFixture, first: dict, second: dict) -> None:
    assert all(
        first[key] != second[key]
        for key in ("assignment", "conversation_id", "run_id", "approval", "task_id")
    )
    async with fx.client("requester") as owner, fx.client("manager") as manager:
        visible, other = await asyncio.gather(_visible(owner), _visible(manager))
        for row in (first, second):
            item = visible[str(row["approval"])]
            assert item["room_id"] == str(fx.room_id) and item["assignment_id"] == str(
                row["assignment"]
            )
            assert item["source"] == "room" and item["conversation_id"] is None
            assert str(row["run_id"]) not in str(item) and str(row["conversation_id"]) not in str(
                item
            )
            assert str(row["approval"]) not in other
            (action,) = item["actions"]
            assert "resolve_relative_date" not in str(item)
            assert action["args"] is None and action["description"] is None
            assert action["allowed_decisions"] == ["approve", "reject"]
            await checked(owner, "GET", f"/api/conversations/{row['conversation_id']}", 404)
            await checked(manager, "POST", _path(row), 404, json=APPROVE)


async def _resumed(fx: WorkFixture, message: UUID, paused: dict, status: str) -> dict[str, Any]:
    runs = await _observe(
        fx,
        PHYSICAL,
        message,
        "completed physical resume",
        lambda r: (
            len(r) == 2
            and r[1]["status"] == "completed"
            and r[1]["observed_status"] == "completed"
            and r[1]["command_cleared"]
        ),
    )
    parent, resumed = runs
    assert resumed["worker_instance_id"] and resumed["started_at"] and resumed["completed_at"]
    assert resumed["owner_generation"] > 0
    assert parent["status"] == "interrupted" and parent["run_id"] == paused["run_id"]
    assert parent["reviewed_tools"] == 0
    assert resumed["reviewed_tools"] == (1 if status == "approved" else 0)
    assert (
        parent["input_source"] == parent["source"] == "chat" and resumed["input_source"] == "resume"
    )
    assert parent["conversation_source"] == resumed["conversation_source"] == "room"
    assert parent["run_source"] == resumed["run_source"] == "CHAT"
    assert parent["input_id"] != resumed["input_id"]
    assert parent["conversation_id"] == resumed["conversation_id"] == paused["conversation_id"]
    assert parent["assignment"] == resumed["assignment"] == paused["assignment"]
    assert resumed["source"] == "resume" and resumed["parent_run_id"] == parent["run_id"]
    (decision,) = await _rows(fx, PAUSED, message)
    assert decision["status"] == status and decision["decision_no"] == 1
    assert decision["resumed_run_id"] == resumed["run_id"]
    expected = ("inbox", ["approve"]) if status == "approved" else ("expiry", ["reject"])
    assert (decision["channel"], decision["decisions"]) == expected
    return resumed


async def _unschedulable(
    fx: WorkFixture, paused: dict, message: UUID, *, revoked: bool = False
) -> None:
    (current,) = await _rows(fx, PAUSED, message)
    if current["status"] == "pending":
        await _clock(fx, paused)
        await expire_due()
    (final,) = await _observe(
        fx,
        PAUSED,
        message,
        "non-resumable expiry",
        lambda rows: len(rows) == 1 and rows[0]["status"] == ("canceled" if revoked else "expired"),
    )
    assert final["resumed_run_id"] is None
    if revoked:
        # Revocation retires an unanswered wait. No human decision was made.
        assert final["decision_no"] == 0 and not final["decisions"]
    else:
        assert final["decision_no"] == 1 and final["channel"] == "expiry" and not final["decisions"]
    (original,) = await _rows(fx, PHYSICAL, message)
    assert original["run_id"] == paused["run_id"] and original["parent_run_id"] is None


async def _verify(fixture: WorkFixture, workers: Any) -> dict[str, Any]:
    """Receipts contain status and run counts. All users, grants, and clocks belong to this lane."""
    from work_approval_access import permission, verify_held, verify_period
    from work_approval_question import verify_question

    fx = fixture
    await workers.start()
    first_message = await _admit(fx, fx.agent_a)
    second_message = await _admit(fx, fx.agent_a)
    first, second = await asyncio.gather(
        _wait(fx, first_message, fx.agent_a), _wait(fx, second_message, fx.agent_a)
    )
    await _projection(fx, first, second)
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    # Deliberately pause one real worker after it receives an actual job. The occupied
    # slot provides a deterministic backlog while the API remains available to deciders.
    armed = directory / "hold-next-claimed-job"
    held_before = len(observations_for(directory, "held_claim"))
    armed.touch(exist_ok=False)
    try:
        held_message = await _admit(fx, fx.agent_a)
        limit = monotonic() + 50
        while len(observations_for(directory, "held_claim")) == held_before:
            if monotonic() >= limit:
                raise AssertionError("The separate worker did not claim the expected filler")
            await asyncio.sleep(0.2)
        (holder,) = await _rows(fx, PHYSICAL, held_message)
        claim = observations_for(directory, "held_claim")[-1]
        assert claim["run_id"] == str(holder["run_id"])
        assert claim["input_id"] == str(holder["input_id"])
        filler = await _admit(fx, fx.agent_a)
        await _clock(fx, second)
        async with fx.client("requester") as client:
            await asyncio.gather(
                checked(client, "POST", _path(first), 200, json=APPROVE), expire_due()
            )
            await checked(client, "POST", _path(first), 409, json=APPROVE)
            await checked(client, "POST", _path(second), 409, json=APPROVE)
    finally:
        armed.unlink(missing_ok=True)

    approved, expired = await asyncio.gather(
        _resumed(fx, first_message, first, "approved"),
        _resumed(fx, second_message, second, "expired"),
    )
    one, two = sorted((approved, expired), key=lambda run: run["started_at"])
    assert one["completed_at"] <= two["started_at"], "Two room-agent resumptions overlapped"
    revoked = await _wait(fx, filler, fx.agent_a)
    (ordinary,) = await _rows(fx, PHYSICAL, filler)
    assert two["completed_at"] <= ordinary["started_at"], (
        "A new task displaced a ready continuation"
    )

    await verify_held(fx, workers, held_message)
    await verify_period(fx)
    question = await verify_question(fx)

    no_reject_message = await _admit(fx, fx.agent_c)
    no_reject = await _wait(fx, no_reject_message, fx.agent_c)
    assert [action["allowed_decisions"] for action in no_reject["actions"]] == [["approve"]]
    await _unschedulable(fx, no_reject, no_reject_message)
    async with fx.client("manager") as manager:
        await revoke(manager, str(fx.agent_grants[fx.agent_a]))
    await permission(fx, "can_run", f"agent:{fx.agent_a}", False)
    async with fx.client("requester") as owner:
        assert str(revoked["approval"]) not in await _visible(owner)
        await checked(owner, "POST", _path(revoked), 404, json=APPROVE)
    await _unschedulable(fx, revoked, filler, revoked=True)
    await expire_due()
    await workers.restart()
    assert (
        len(await _rows(fx, PHYSICAL, filler))
        == len(await _rows(fx, PHYSICAL, no_reject_message))
        == 1
    )
    assert (
        len(await _rows(fx, PHYSICAL, first_message))
        == len(await _rows(fx, PHYSICAL, second_message))
        == 2
    )
    return {
        "simultaneous_pending_distinct_tasks": 2,
        "native_question": question,
        "decisions": {
            "requester_http": 1,
            "rejectable_expiry": 1,
            "repeat_http_status": 409,
        },
        "expiry_driver": "isolated row deadline plus production expire_due service",
        "linked_completed_resumes": {"approved": 1, "expired_rejection": 1},
        "physical_owner_generations": {
            "approved": [first["owner_generation"], approved["owner_generation"]],
            "expired_rejection": [second["owner_generation"], expired["owner_generation"]],
        },
        "reviewed_tool_completions": {
            "approved": approved["reviewed_tools"],
            "expired_rejection": expired["reviewed_tools"],
        },
        "same_agent_resumes_overlapped": False,
        "ordinary_queue_started_after_resumes": True,
        "physical_resumes_after_nonrejectable_expiry": 0,
        "physical_resumes_after_revocation": 0,
        "room_manager_decision_status": 404,
        "revoked_requester_decision_status": 404,
        "private_thread_status": 404,
        "ordinary_org_off_decision": {
            "physical_resumes_while_held": 0,
            "after_reenable": 1,
        },
        "room_period_replaced": {
            "decision_after_loss": 404,
            "decision_after_rejoin": 404,
            "physical_resumes": 0,
        },
    }


async def verify(fixture: WorkFixture, workers: Any) -> dict[str, Any]:
    directory = Path(os.environ["ROOMS_WORK_OBSERVATIONS"])
    marker = directory / "record-job-starts"
    marker.touch(exist_ok=False)
    try:
        evidence = await _verify(fixture, workers)
        async with fixture.db() as db:
            physical = (
                await db.execute(
                    text("""
                SELECT r.id, i.id FROM conversation_runs r
                JOIN conversations c ON c.id = r.conversation_id AND c.source = 'room'
                JOIN conversation_run_inputs i ON i.run_id = r.id
                WHERE r.tenant_id = :tenant AND r.org_id = :org AND r.user_id = :user
            """),
                    {
                        "tenant": fixture.tenant_id,
                        "org": fixture.org_id,
                        "user": fixture.requester_id,
                    },
                )
            ).all()
        pids = {entry["pid"] for entry in workers.history if entry["role"] == "worker"}
        observed = {
            (row["run_id"], row["input_id"])
            for row in observations_for(directory, "job_start")
            if row["process"] == "app.jobs.worker" and row["pid"] in pids
        }
        expected = {(str(run), str(input_id)) for run, input_id in physical}
        assert len(expected) >= 8 and expected.issubset(observed), (
            "Room work ran outside the verified workers"
        )
        return {**evidence, "separate_worker_physical_runs": len(expected)}
    finally:
        marker.unlink(missing_ok=True)
