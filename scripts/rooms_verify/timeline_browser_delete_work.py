"""Reconcile an acknowledged room-post deletion with its separately selected native stop."""

# ruff: noqa: S101 -- assertions are the browser acceptance contract.
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from ag_ui_acceptance.processes import command
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomMessage, RoomRequest
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomAssignmentRun
from sqlalchemy import select
from timeline_answer import ASK_MARKER, observe_protected_worker
from timeline_policy_commands import Command, accepted
from timeline_policy_config import company_policies
from work_approval import _observe

if TYPE_CHECKING:
    from timeline_browser import BrowserStack
    from timeline_browser_server import BrowserServer
    from work_fixtures import WorkFixture


_ATTEMPTS = """
    SELECT a.id, a.agent_id, a.status, a.wait_reason, a.outcome, a.is_current, l.run_id,
           r.status AS physical, r.worker_instance_id, w.status AS question, w.resumed_run_id
      FROM room_requests q
      JOIN room_assignments a ON a.request_id = q.id AND a.room_id = q.room_id
      JOIN room_assignment_runs l ON l.assignment_id = a.id AND l.room_id = q.room_id
      JOIN conversation_runs r ON r.id = l.run_id AND r.conversation_id = l.conversation_id
      JOIN room_question_waits w ON w.run_id = l.run_id AND w.assignment_id = a.id
                               AND w.kind = 'question'
     WHERE q.message_id = :message AND q.room_id = :room
"""

_EXPECTED = {
    "upstream_deletes": 2,
    "verified_deletes": 1,
    "explicit_cancels": 1,
    "remain_active": 1,
    "peer_prompts": 0,
}


async def _prepare(fx: WorkFixture) -> tuple[UUID, UUID, UUID, UUID]:
    # Both assignees share one source revision, execute different native runs, and
    # remain waiting without any timer, external model, or job-test shortcut.
    request = Command(
        fx.room_id,
        uuid4(),
        {
            "operation": "room_post",
            "text": ASK_MARKER,
            "audience": "room",
            "recipientIds": [
                {"kind": "agent", "id": str(agent)} for agent in (fx.agent_b, fx.agent_c)
            ],
        },
    )
    async with fx.client() as requester:
        posted = await accepted(request, requester)
    message = UUID(posted["messageId"])
    allowed = {UUID(value) for value in posted["assignmentIds"]}
    assert len(allowed) == 2
    assert posted["messageVersion"] == 1
    waiting = await observe_protected_worker(
        fx,
        message,
        2,
        _observe(
            fx,
            _ATTEMPTS,
            message,
            "two independent native waits before deleting their post",
            lambda rows: (
                len(rows) == 2
                and all(
                    (r["physical"], r["status"], r["wait_reason"], r["question"])
                    == ("interrupted", "waiting", "question", "pending")
                    for r in rows
                )
            ),
        ),
    )
    by_agent = {r["agent_id"]: r["id"] for r in waiting}
    assert set(by_agent.values()) == allowed
    assert len({r["run_id"] for r in waiting}) == 2
    assert all(r["worker_instance_id"] and r["is_current"] for r in waiting)
    return (
        message,
        UUID(posted["requestId"]),
        by_agent[fx.agent_b],
        by_agent[fx.agent_c],
    )


async def _reconcile(
    fx: WorkFixture,
    message: UUID,
    request: UUID,
    stopped: UUID,
    sibling: UUID,
    clicked: dict[str, Any],
) -> None:
    for key, count in _EXPECTED.items():
        assert type(clicked.get(key)) is int, key
        assert clicked[key] == count, key
    assert type(clicked.get("observations")) is int
    assert clicked["observations"] >= 2
    observed = await _observe(
        fx,
        _ATTEMPTS,
        message,
        "only the explicitly stopped question is retired",
        lambda rows: (
            len(rows) == 2
            and {r["id"]: r["status"] for r in rows} == {stopped: "canceled", sibling: "waiting"}
        ),
    )
    first, other = (next(r for r in observed if r["id"] == key) for key in (stopped, sibling))
    assert (first["outcome"], first["question"]) == ("stopped_interrupted", "canceled")
    assert (other["wait_reason"], other["question"]) == ("question", "pending")
    assert all(r["physical"] == "interrupted" and r["resumed_run_id"] is None for r in observed)
    assert all(r["is_current"] and r["worker_instance_id"] for r in observed)
    async with fx.db() as db:
        post = await db.get_one(RoomMessage, message)
        root = await db.get_one(RoomRequest, request)
        assert root.message_id == post.id
        assert root.room_id == fx.room_id
        assert post.current_version == 2
        assert root.run_count == 2
        versions = list(
            await db.scalars(
                select(RoomMessageVersion)
                .where(
                    RoomMessageVersion.message_id == message,
                    RoomMessageVersion.room_id == fx.room_id,
                )
                .order_by(RoomMessageVersion.version)
            )
        )
        assert [(v.version, v.state, v.body) for v in versions] == [
            (1, "posted", ASK_MARKER),
            (2, "deleted", None),
        ]
        receipts = list(
            await db.scalars(
                select(RoomCommandReceipt).where(RoomCommandReceipt.room_id == fx.room_id)
            )
        )
        assert sorted(r.operation for r in receipts) == [
            "room_cancel",
            "room_delete",
            "room_post",
        ]
        delete, cancel = (
            next(r for r in receipts if r.operation == f"room_{op}") for op in ("delete", "cancel")
        )
        for op, row in (("delete", delete), ("cancel", cancel)):
            assert (row.command_id, row.id, row.actor_user_id) == (
                UUID(clicked[f"{op}_command"]),
                UUID(clicked[f"{op}_receipt"]),
                fx.requester_id,
            )
        assert versions[1].receipt_id == delete.id
        assert delete.command_id != cancel.command_id
        removed = (
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.room_id == fx.room_id, RoomEvent.kind == "message.deleted"
                )
            )
        ).one()
        assert (removed.message_id, removed.origin_id, removed.object_version) == (
            message,
            delete.id,
            2,
        )
        control = (
            await db.scalars(select(RoomWorkCommand).where(RoomWorkCommand.room_id == fx.room_id))
        ).one()
        assert (
            control.operation,
            control.client_request_id,
            control.expected_assignment_id,
        ) == ("cancel", cancel.command_id, stopped)
        runs = list(
            await db.scalars(
                select(RoomAssignmentRun.run_id).where(RoomAssignmentRun.room_id == fx.room_id)
            )
        )
        assert set(runs) == {first["run_id"], other["run_id"]}
        assert len(runs) == 2


async def verify_browser_delete_work(
    fixture: WorkFixture, stack: BrowserStack, server: BrowserServer, folder: Path
) -> dict[str, int]:
    fx = await fixture.sibling_room()
    async with company_policies(fx) as policy:
        await policy.publish("off")
        message, request, stopped, sibling = await _prepare(fx)
        with tempfile.TemporaryDirectory(dir=server.logs, prefix="r19-browser-") as private:
            exchange = Path(private) / "receipt.json"
            config = Path(private) / "config.json"
            config.write_text(
                json.dumps(
                    {
                        "app_url": server.origin,
                        "api_url": stack.api_bases[0],
                        "second_api_url": stack.api_bases[1],
                        "org_id": str(fx.org_id),
                        "room_id": str(fx.room_id),
                        "request_id": str(request),
                        "message_id": str(message),
                        "other_message_id": str(message),
                        "assignment_id": str(stopped),
                        "other_assignment_id": str(sibling),
                        "requester": fx.identities.accounts["requester"],
                        "manager": fx.identities.accounts["manager"],
                        "exchange": str(exchange),
                    }
                )
            )
            await asyncio.to_thread(
                command,
                "r19-delete-work-browser",
                ["node", str(Path(__file__).with_suffix(".mjs")), str(config)],
                server.web,
                server.env,
                server.logs,
                timeout=300,
            )
            clicked = json.loads(exchange.read_bytes())
        await _reconcile(fx, message, request, stopped, sibling, clicked)
    proof = {
        **_EXPECTED,
        "observations": clicked["observations"],
        "message_versions": 2,
        "durable_deletions": 1,
        "durable_cancellations": 1,
        "physical_runs": 2,
        "resumes_after_delete": 0,
    }
    (folder / "r19-delete-work-browser.json").write_text(json.dumps(proof, indent=2) + "\n")
    return proof
