"""Run the real native connection guard through both Room APIs and the isolated worker."""

from __future__ import annotations

import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import UUID

from room_http import checked
from timeline_client import post
from timeline_clock_followup import clock_steer_enabled
from timeline_connection_held import Decision, hold_instruction, verify_held_result
from timeline_faults import _failure_locations
from timeline_faults_approval import _cursors
from timeline_faults_membership import _snapshot
from work_approval import PHYSICAL, _observe, _rows

from app.agent_runtime.e2e_room_connection_script import (
    ROOM_CONNECTION_HELD_MARKER,
    ROOM_CONNECTION_MARKER,
)
from app.services.ag_ui_start_input import start_message_id

if TYPE_CHECKING:
    from pathlib import Path

    from timeline_connection_endpoint import NewsEndpoint
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


async def _verify_decision(
    fx: WorkFixture, stack: TimelineStack, endpoint: NewsEndpoint, decision: Decision
) -> dict[str, Any]:
    from timeline_connection_agent import create_connection_agent, repair_connection
    from timeline_connection_decisions import (
        approve_retried_news,
        await_connection_wait,
        decide_connection,
    )

    initial_calls = endpoint.calls
    initial_valid = endpoint.valid_calls
    agent = await create_connection_agent(fx)
    peer = replace(fx, api_base=stack.api_bases[1])
    async with fx.client("requester") as requester, peer.client("requester") as other:
        cursors = await _cursors(fx, stack)
        sent = await post(requester, fx.room_id, ROOM_CONNECTION_MARKER, recipient_ids=(agent,))
        message = UUID(sent["messageId"])
        (assignment,) = map(UUID, sent["assignmentIds"])
        waiting = await await_connection_wait(
            fx,
            stack,
            requester,
            message,
            assignment,
            cursors=cursors,
            private_markers=endpoint.private_markers,
        )
        notices = (await checked(other, "GET", "/api/notifications", 200)).json()["items"]
        required = [
            n
            for n in notices
            if n["kind"] == "room.connection" and f"item={waiting.id}" in n["link"]
        ]
        if len(required) != 1:
            raise AssertionError(
                "The current requester must have one notice for this connection wait"
            )
        (parent,) = await _rows(fx, PHYSICAL, message)
        if (
            parent["assignment"],
            parent["run_id"],
            parent["conversation_id"],
            parent["status"],
            parent["source"],
        ) != (
            assignment,
            waiting.run_id,
            waiting.conversation_id,
            "interrupted",
            "chat",
        ) or not parent["worker_instance_id"]:
            raise AssertionError("Connection wait must belong to the original paused Room worker")
        receipt, streak = await hold_instruction(fx, requester, other, message, assignment, parent)
        if decision == "retry":
            await repair_connection(fx, agent)
        if endpoint.calls != initial_calls:
            raise AssertionError("News endpoint was called before the requester decided")
        await decide_connection(fx, stack, requester, waiting, decision)
        approval_run = None
        if decision == "retry":

            async def before_approval() -> None:
                if endpoint.calls != initial_calls:
                    raise AssertionError(
                        "Repairing the credential executed the unapproved news request"
                    )

            approval_run = await approve_retried_news(
                fx, requester, message, assignment, before_approval=before_approval
            )
        remaining = (await checked(other, "GET", "/api/notifications", 200)).json()["items"]
        if any(n["id"] == required[0]["id"] for n in remaining):
            raise AssertionError("The resolved connection notice remained actionable")
        expected = 3 if decision == "retry" else 2
        rows = await _observe(
            fx,
            PHYSICAL,
            message,
            f"{decision} connection continuation",
            lambda runs: (
                len(runs) == expected and runs[-1]["observed_status"] in {"completed", "canceled"}
            ),
        )
        (origin,) = await _rows(
            fx,
            """
            SELECT i.input_payload, v.body, i.admission_policy_version = v.policy_version
                   AND i.admission_policy_snapshot ->> 'surface' = 'room_text'
                   AND r.metadata_json -> 'conversation_gate_admission' ->> 'surface' = 'room_text'
                   AND length(d.input_digest) = 64 AND length(v.body_digest) = 64 AS admitted
            FROM room_requests q
            JOIN room_message_versions v ON v.message_id = q.message_id AND v.room_id = q.room_id
                 AND v.version = 1 AND v.state = 'posted'
            JOIN room_deliveries d ON d.request_id = q.id AND d.room_id = q.room_id
            JOIN conversation_run_inputs i ON i.id = d.input_id AND i.id = d.id
            JOIN conversation_runs r ON r.id = i.run_id AND r.conversation_id = d.conversation_id
            WHERE q.message_id = :message AND q.room_id = :room AND d.status = 'accepted'
            """,
            message,
        )
        graph_id = start_message_id(
            waiting.conversation_id, str(parent["input_id"]), "room-post", protected=True
        )
        if not (
            origin["admitted"]
            and origin["body"] == ROOM_CONNECTION_MARKER
            and origin["input_payload"]
            == {"messages": [{"role": "user", "id": graph_id, "content": ROOM_CONNECTION_MARKER}]}
            and parent["input_source"] == "chat"
            and parent["parent_run_id"] is None
        ):
            raise AssertionError("The original input must match the admitted Room post")
        for index, row in enumerate(rows):
            checks = {
                "assignment": row["assignment"] == assignment,
                "conversation": row["conversation_id"] == waiting.conversation_id,
                "conversation_source": row["conversation_source"] == "room",
                "run_source": row["run_source"] == "CHAT",
                "worker": bool(row["worker_instance_id"]),
            }
            if index:
                checks["command_cleared"] = row["command_cleared"]
            if missing := [name for name, passed in checks.items() if not passed]:
                raise AssertionError(f"Physical run {index} failed checks: {missing}")
        if any(
            child["parent_run_id"] != previous["run_id"]
            or child["source"] != "resume"
            or child["input_source"] != "resume"
            for previous, child in zip(rows[:-1], rows[1:], strict=True)
        ) or (approval_run is not None and approval_run != rows[1]["run_id"]):
            raise AssertionError("The approved continuation must descend from this connection wait")
        if decision != "cancel" and rows[-1]["observed_status"] != "completed":
            raise AssertionError("Expected the provider to complete the connection continuation")
        note = await verify_held_result(fx, message, decision, receipt, rows[1], rows[-1], streak)
        calls = endpoint.calls - initial_calls
        if (calls, endpoint.valid_calls - initial_valid) != (int(decision == "retry"),) * 2:
            raise AssertionError("Unexpected number of real synthetic endpoint requests")
        private = (
            ROOM_CONNECTION_HELD_MARKER,
            str(waiting.id),
            str(note),
            str(waiting.run_id),
            str(waiting.conversation_id),
            waiting.interrupt_id,
            waiting.token,
            *endpoint.private_markers,
        )
        for replica in (fx, peer):
            async with replica.client("manager") as manager:
                snapshot = json.dumps(await _snapshot(manager, fx.room_id), ensure_ascii=False)
            if any(value in snapshot for value in private):
                raise AssertionError(
                    "Another member received private connection or instruction data"
                )
            if decision != "skip":
                async with replica.client("requester") as owner:
                    entries = (await _snapshot(owner, fx.room_id))["items"]
                matches = [entry for entry in entries if entry["id"] == str(note)]
                if len(matches) != 1 or matches[0]["status"] != "needs_review":
                    raise AssertionError(
                        "The requester's timeline did not show their undelivered note"
                    )
        return {
            "decision": decision,
            "physical_runs": len(rows),
            "endpoint_calls": calls,
            "successful_native_approvals": int(approval_run is not None),
            "held_disposition": "dispatched" if decision == "skip" else "needs_review",
            "provider_receives_held": decision == "skip",
            "public_terminal_snapshots_checked": 2,
            "requester_replay_replicas": 2,
            "additional_assignments": 0,
            "tokens_charged_by_held_command": 0,
        }


async def verify_connection_wait(
    fx: WorkFixture, stack: TimelineStack, output: Path
) -> dict[str, Any]:
    from timeline_connection_endpoint import connection_endpoint

    results: dict[str, Any] = {}
    failures: list[Exception] = []
    decisions: tuple[Decision, ...] = ("skip", "cancel", "retry")
    async with clock_steer_enabled(fx), connection_endpoint(stack) as endpoint:
        for decision in decisions:
            try:
                results[decision] = await _verify_decision(
                    await fx.sibling_room(), stack, endpoint, decision
                )
            except Exception as exc:  # noqa: BLE001 -- independent source rooms and credentials
                failures.append(exc)
                results[decision] = {"failed": _failure_locations(exc)}
            (output / "connection_wait.json").write_text(json.dumps(results, indent=2) + "\n")
    if failures:
        raise ExceptionGroup("Room connection wait acceptance failed", failures)
    return results
