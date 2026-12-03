"""Match a terminal Room card's Chromium action to its two physical runs in PostgreSQL."""

# ruff: noqa: S101 -- assertions define the acceptance contract.
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from ag_ui_acceptance.processes import command
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from sqlalchemy import select
from timeline_policy_commands import accepted, post

if TYPE_CHECKING:
    from timeline_browser import BrowserStack
    from timeline_browser_server import BrowserServer
    from work_fixtures import WorkFixture

_ROOT = "E2E_ROOM_LITERAL_MENTION 초안에서 확인할 항목을 정리해 주세요."
_FOLLOWUP = "검토한 초안에 다음 확인 일정을 덧붙여 주세요."


async def _completed(fixture: WorkFixture, assignment_id: UUID) -> None:
    async with asyncio.timeout(120):
        while True:
            async with fixture.db() as db:
                state = await db.scalar(
                    select(RoomAssignment.status).where(
                        RoomAssignment.room_id == fixture.room_id,
                        RoomAssignment.id == assignment_id,
                    )
                )
            if state == "completed":
                return
            if state in ("failed", "rejected", "canceled"):
                raise AssertionError(
                    "The browser fixture did not produce a completed predecessor"
                )
            await asyncio.sleep(0.25)


async def verify_browser_followup(
    fixture: WorkFixture, stack: BrowserStack, server: BrowserServer, folder: Path
) -> dict[str, int]:
    evidence_path = folder / "r13-browser.json"
    evidence_path.write_text(json.dumps({"status": "pending", "phase": "predecessor"}) + "\n")
    sibling = await fixture.sibling_room()
    async with sibling.client() as client:
        root = await accepted(post(sibling.room_id, _ROOT, sibling.agent_a), client)
    original_ids = root["assignmentIds"]
    assert len(original_ids) == 1
    assert root["messageVersion"] == 1
    prior = UUID(original_ids[0])
    await _completed(sibling, prior)
    async with sibling.db() as db:
        original = await db.get_one(RoomAssignment, prior)
        assert original.request_id == UUID(root["requestId"])
        task_id, request_id = original.task_id, original.request_id
    with tempfile.TemporaryDirectory(dir=server.logs, prefix="r13-browser-") as private:
        exchange = Path(private) / "exchange.json"
        state = {
            "app_url": server.origin,
            "api_url": stack.api_bases[0],
            "second_api_url": stack.api_bases[1],
            "room_id": str(sibling.room_id),
            "org_id": str(sibling.org_id),
            "task_id": str(task_id),
            "request_id": str(request_id),
            "message_id": root["messageId"],
            "assignment_id": str(prior),
            "instruction": _FOLLOWUP,
            "requester": sibling.identities.accounts["requester"],
            "exchange": str(exchange),
            "evidence": str(evidence_path),
        }
        with tempfile.NamedTemporaryFile(mode="w", dir=private) as config:
            json.dump(state, config)
            config.flush()
            await asyncio.to_thread(
                command,
                "r13-browser",
                ["node", str(Path(__file__).with_suffix(".mjs")), config.name],
                server.web,
                server.env,
                server.logs,
                timeout=240,
            )
        clicked = json.loads(exchange.read_bytes())
    evidence_path.write_text(json.dumps({"status": "pending", "phase": "database"}) + "\n")
    successor = UUID(clicked["successor"])
    async with sibling.db() as db:
        req = (
            await db.scalars(
                select(RoomRequest).where(RoomRequest.room_id == sibling.room_id)
            )
        ).one()
        assert (req.id, req.message_id, req.run_count) == (
            request_id,
            UUID(root["messageId"]),
            2,
        )
        original_message = await db.get_one(RoomMessage, req.message_id)
        revision = (
            await db.scalars(
                select(RoomMessageVersion).where(
                    RoomMessageVersion.message_id == req.message_id
                )
            )
        ).one()
        assert original_message.current_version == revision.version == 1
        assert original_message.body == revision.body == _ROOT
        admissions = list(
            await db.scalars(
                select(RoomCommandReceipt).where(
                    RoomCommandReceipt.room_id == sibling.room_id
                )
            )
        )
        assert sorted(row.operation for row in admissions) == [
            "room_followup",
            "room_post",
        ]
        receipt = next(row for row in admissions if row.operation == "room_followup")
        assert (receipt.id, receipt.command_id, receipt.actor_user_id) == (
            UUID(clicked["receipt"]),
            UUID(clicked["command"]),
            sibling.requester_id,
        )
        sub = (
            await db.scalars(
                select(RoomSupplement).where(RoomSupplement.room_id == sibling.room_id)
            )
        ).one()
        assert (
            sub.receipt_id,
            sub.task_id,
            sub.request_id,
            sub.assignment_id,
            sub.requester_user_id,
            sub.placement,
            sub.body,
        ) == (
            receipt.id,
            task_id,
            request_id,
            prior,
            sibling.requester_id,
            "next_attempt",
            _FOLLOWUP,
        )
        notice = (
            await db.scalars(
                select(RoomEvent).where(
                    RoomEvent.room_id == sibling.room_id,
                    RoomEvent.kind == "supplement.accepted",
                )
            )
        ).one()
        assert (notice.origin_id, notice.audience, notice.recipient_user_id) == (
            receipt.id,
            "requester",
            sibling.requester_id,
        )
        attempts = list(
            await db.scalars(
                select(RoomAssignment)
                .where(RoomAssignment.room_id == sibling.room_id)
                .order_by(RoomAssignment.attempt_no)
            )
        )
        assert [
            (a.id, a.attempt_no, a.is_current, a.supplement_id) for a in attempts
        ] == [(prior, 1, False, None), (successor, 2, True, sub.id)]
        assert all(
            (a.request_id, a.task_id, a.agent_id, a.status)
            == (req.id, task_id, sibling.agent_a, "completed")
            for a in attempts
        )
        rows = (
            await db.execute(
                select(
                    RoomAssignmentRun.assignment_id,
                    RoomAssignmentRun.turn_kind,
                    ConversationRun,
                    ConversationRunInput,
                )
                .select_from(RoomAssignmentRun)
                .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
                .join(
                    ConversationRunInput,
                    ConversationRunInput.run_id == ConversationRun.id,
                )
                .where(RoomAssignmentRun.request_id == req.id)
                .order_by(RoomAssignmentRun.request_run_number)
            )
        ).all()
        assert len(rows) == 2
        assert rows[0][2].id != rows[1][2].id
        assert all(
            run.status == "completed" and run.worker_instance_id
            for _, _, run, _ in rows
        )
        assert [(ident, kind) for ident, kind, _, _ in rows] == [
            (prior, "requester"),
            (successor, "requester"),
        ]
        assert _FOLLOWUP not in str(rows[0][3].input_payload)
        assert _FOLLOWUP in str(rows[1][3].input_payload)
    evidence = {
        "browser_commands": clicked["commands"],
        "observations": clicked["observations"],
        "visible_acknowledgements": 1,
        "followup_receipts": 1,
        "supplements": 1,
        "requests": 1,
        "tasks": 1,
        "physical_runs": 2,
        "completed_successors": 1,
        "root_revisions": 1,
    }
    evidence_path.write_text(json.dumps({"status": "passed", **evidence}, indent=2) + "\n")
    return evidence
