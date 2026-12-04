"""Reconcile ordinary Chromium Room replies with exact native waits, receipts, and resumes."""

# ruff: noqa: S101 -- assertions compare controlled browser observations with durable work.
from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from ag_ui_acceptance.processes import command
from app.models.room_journal import RoomCommandReceipt
from sqlalchemy import select
from timeline_answer import ASK_MARKER, OPTION_MARKER, awaited_question, verify_resumption
from timeline_policy_commands import accepted, post
from timeline_policy_config import company_policies

if TYPE_CHECKING:
    from timeline_browser import BrowserStack
    from timeline_browser_server import BrowserServer
    from work_fixtures import WorkFixture

_EXPECTED = {
    "accepted": 200,
    "stale": 409,
    "manager_detail": 404,
    "manager_forms": 0,
    "requester_posts": 2,
    "refreshed": 1,
}


async def _verify_form(
    fixture: WorkFixture,
    stack: BrowserStack,
    server: BrowserServer,
    marker: str,
    *,
    winner_surface: str,
    failure_site: Path,
) -> dict[str, Any]:
    fx = await fixture.sibling_room()
    async with fx.client() as requester:
        posted = await accepted(post(fx.room_id, marker, fx.agent_b), requester)
        message = UUID(posted["messageId"])
        (assignment_ref,) = posted["assignmentIds"]
        assignment = UUID(assignment_ref)
        wait, item = await awaited_question(fx, message, requester, assignment, marker=marker)

    slot = item["answer"]
    kind = "text" if marker == ASK_MARKER else "option"
    assert slot["kind"] == kind
    if kind == "text":
        answer = "Browser room response " + uuid4().hex
        decision: dict[str, str | int] = {"answer_text": answer}
    else:
        option = slot["options"][1]
        answer = option["label"]
        decision = {"target_index": option["index"], "target_label": answer}

    with tempfile.TemporaryDirectory(dir=server.logs, prefix="room-answer-browser-") as private:
        exchange = Path(private) / "exchange.json"
        state = {
            "app_url": server.origin,
            "api_url": stack.api_bases[0],
            "second_api_url": stack.api_bases[1],
            "org_id": str(fx.org_id),
            "room_id": str(fx.room_id),
            "message_id": str(message),
            "assignment_id": str(assignment),
            "wait_id": str(wait["id"]),
            "requester": fx.identities.accounts["requester"],
            "manager": fx.identities.accounts["manager"],
            "answer_kind": kind,
            "winner_surface": winner_surface,
            "initial_prompt": slot["prompt"],
            "exchange": str(exchange),
            "failure_site": str(failure_site),
            **decision,
        }
        # Credentials and the private fixture prompt never enter a durable transcript.
        with tempfile.NamedTemporaryFile(mode="w", dir=private) as config:
            json.dump(state, config)
            config.flush()
            await asyncio.to_thread(
                command,
                f"room-answer-browser-{winner_surface}-{kind}",
                ["node", str(Path(__file__).with_name("answer-browser.mjs")), config.name],
                server.web,
                server.env,
                server.logs,
                timeout=240,
            )
        clicked = json.loads(exchange.read_bytes())
    for key, expected in _EXPECTED.items():
        if type(clicked.get(key)) is not int or clicked[key] != expected:
            raise AssertionError(f"Browser did not establish the expected {key} for {kind}")

    assert clicked["winner_surface"] == winner_surface
    winner = UUID(clicked["command"])
    loser = UUID(clicked["stale_command"])
    receipt = UUID(clicked["receipt"])
    assert winner != loser
    resumed = await verify_resumption(fx, message, wait, answer, marker=marker)
    async with fx.db() as db:
        rows = list(
            await db.scalars(
                select(RoomCommandReceipt).where(
                    RoomCommandReceipt.room_id == fx.room_id,
                    RoomCommandReceipt.operation == "room_answer",
                )
            )
        )
        assert len(rows) == 1
        row = rows[0]
        assert (row.id, row.command_id, row.actor_user_id) == (receipt, winner, fx.requester_id)
        assert row.member_period_id is not None
        assert row.result is not None
        assert row.result["waitId"] == str(wait["id"])
        assert row.result["assignmentId"] == str(assignment)
    return {
        **_EXPECTED,
        "winner_surface": winner_surface,
        **resumed,
        "decision_receipts": 1,
        "stale_receipts": 0,
    }


async def _run_forms(
    fixture: WorkFixture,
    stack: BrowserStack,
    server: BrowserServer,
    path: Path,
    markers: tuple[str, ...],
    winner_surface: str,
) -> dict[str, dict[str, Any]]:
    completed: dict[str, dict[str, Any]] = {}
    active = "policy"
    try:
        async with company_policies(fixture) as policies:
            await policies.publish("off")
            for marker in markers:
                active = "text" if marker == ASK_MARKER else "option"
                completed[active] = await _verify_form(
                    fixture,
                    stack,
                    server,
                    marker,
                    winner_surface=winner_surface,
                    failure_site=path.with_suffix(".failure.json"),
                )
            active = "policy_restore"
    except Exception as exc:
        # Keep completed counters even when a later case fails. Captures exclude private inputs.
        await asyncio.to_thread(
            path.write_text,
            json.dumps(
                {
                    "status": "failed",
                    "case": active,
                    "winner_surface": winner_surface,
                    "error_type": type(exc).__name__,
                    "completed": completed,
                },
                indent=2,
            )
            + "\n",
        )
        raise
    await asyncio.to_thread(path.write_text, json.dumps(completed, indent=2) + "\n")
    return completed


async def verify_answer_browser(
    fixture: WorkFixture, stack: BrowserStack, server: BrowserServer, folder: Path
) -> dict[str, dict[str, Any]]:
    """Exercise both supported native question forms in the assignment detail."""
    return await _run_forms(
        fixture,
        stack,
        server,
        folder / "room-answer-browser.json",
        (ASK_MARKER, OPTION_MARKER),
        "detail",
    )


async def verify_inline_answer_browser(
    fixture: WorkFixture, stack: BrowserStack, server: BrowserServer, folder: Path
) -> dict[str, dict[str, Any]]:
    """Prove a requester can answer directly from the timeline in another fresh Room."""
    return await _run_forms(
        fixture,
        stack,
        server,
        folder / "room-inline-answer-browser.json",
        (OPTION_MARKER,),
        "timeline",
    )
