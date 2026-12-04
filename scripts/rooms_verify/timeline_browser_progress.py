"""Verify a protected Room worker's checked cumulative output in two Chromium sessions."""

# ruff: noqa: S101 -- assertions define the acceptance contract.
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING

from ag_ui_acceptance.processes import command
from app.agent_runtime.e2e_room_progress_script import (
    ROOM_PROGRESS_EMAIL,
    ROOM_PROGRESS_EXPECTED,
    ROOM_PROGRESS_MARKER,
)
from app.models.conversation_run import ConversationRun
from app.models.room_work import RoomAssignment
from app.models.room_work_execution import RoomAssignmentRun
from app.schemas.conversation_gate import ConversationGateConfig
from sqlalchemy import select
from timeline_policy_config import company_policies

if TYPE_CHECKING:
    from timeline_browser import BrowserStack
    from timeline_browser_server import BrowserServer
    from work_fixtures import WorkFixture


async def verify_browser_progress(
    fixture: WorkFixture, stack: BrowserStack, server: BrowserServer, folder: Path
) -> dict:
    sibling = await fixture.sibling_room()
    evidence = folder / "progress-browser.json"
    async with company_policies(sibling) as policies:
        await policies.save(
            ConversationGateConfig(
                web_mode="enforce",
                required_detector="common",
                prohibit_original=False,
                on_detection="redact",
                output_hold="progressive",
            )
        )
        with tempfile.NamedTemporaryFile(mode="w", dir=server.logs) as private:
            json.dump(
                {
                    "app_url": server.origin,
                    "api_url": stack.api_bases[0],
                    "second_api_url": stack.api_bases[1],
                    "org_id": str(sibling.org_id),
                    "room_id": str(sibling.room_id),
                    "agent_id": str(sibling.agent_a),
                    "marker": ROOM_PROGRESS_MARKER,
                    "expected": ROOM_PROGRESS_EXPECTED,
                    "synthetic_email": ROOM_PROGRESS_EMAIL,
                    "requester": sibling.identities.accounts["requester"],
                    "manager": sibling.identities.accounts["manager"],
                    "evidence": str(evidence),
                },
                private,
            )
            private.flush()
            await asyncio.to_thread(
                command,
                "r11-browser-progress",
                ["node", str(Path(__file__).with_suffix(".mjs")), private.name],
                server.web,
                server.env,
                server.logs,
                timeout=240,
            )
        async with sibling.db() as db:
            attempt, run = (
                await db.execute(
                    select(RoomAssignment, ConversationRun)
                    .select_from(RoomAssignment)
                    .join(RoomAssignmentRun, RoomAssignmentRun.assignment_id == RoomAssignment.id)
                    .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
                    .where(RoomAssignment.room_id == sibling.room_id)
                )
            ).one()
            assert attempt.agent_id == sibling.agent_a
            assert attempt.status == run.status == "completed"
            assert run.worker_instance_id
    report = json.loads(evidence.read_bytes())
    assert report["status"] == "passed"
    report["completed_physical_runs"] = 1
    evidence.write_text(json.dumps(report, indent=2) + "\n")
    return report
