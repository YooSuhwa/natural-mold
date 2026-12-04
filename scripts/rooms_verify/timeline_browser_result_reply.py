"""Reconcile three contextual replies to a published result with their actual work in PostgreSQL."""

# ruff: noqa: S101 -- assertions define the browser acceptance contract.
from __future__ import annotations

import asyncio
import json
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from ag_ui_acceptance.processes import command
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_result import RoomAssignmentResult
from app.models.room_supplement import RoomSupplement
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun, RoomExecutionBinding
from sqlalchemy import select
from timeline_browser_followup import _completed
from timeline_policy_commands import Command, accepted, post
from timeline_policy_reads import _page

if TYPE_CHECKING:
    from timeline_browser import BrowserStack
    from timeline_browser_server import BrowserServer
    from work_fixtures import WorkFixture


_ROOT = "E2E_ROOM_LITERAL_MENTION 자료 검토 후 결과를 룸에 남겨 주세요."
_PEER = "공개 결과에 동료의 검토 의견을 남깁니다."
_HUMAN = "팀원들과 논의할 사항을 기록합니다."
_FOLLOWUP = "앞선 검토 결과에 다음 회의 안건을 덧붙여 주세요."


async def _published_result(fx: WorkFixture, peer_base: str, assignment: UUID) -> tuple[UUID, int]:
    other = replace(fx, api_base=peer_base)
    published = 0
    async with fx.client() as requester, other.client("manager") as peer, asyncio.timeout(60):
        while True:
            page = await _page(requester, fx.room_id)
            messages = [
                row
                for row in page["messages"]
                if row["author"]["kind"] == "agent" and row["assignmentId"] == str(assignment)
            ]
            if messages:
                [result] = messages
                peer_page = await _page(peer, fx.room_id)
                if any(r["id"] == result["id"] for r in peer_page["messages"]):
                    return UUID(result["id"]), published
            elif not published:
                detail = await _page(requester, fx.room_id, assignment)
                previews = [
                    r
                    for r in detail["items"]
                    if r["kind"] == "result"
                    and r["assignmentId"] == str(assignment)
                    and r.get("canPublish")
                ]
                if previews:
                    [preview] = previews
                    acknowledgement = await accepted(
                        Command(
                            fx.room_id,
                            uuid4(),
                            {
                                "operation": "room_publish",
                                "resultId": preview["id"],
                                "assignmentId": str(assignment),
                                "expectedVersion": preview["version"],
                            },
                        ),
                        requester,
                    )
                    assert acknowledgement["resultId"] == preview["id"]
                    published = 1
            await asyncio.sleep(0.5)
    raise AssertionError("Both members must be able to read the same published agent result")


async def _reconcile(
    fx: WorkFixture, root: dict, result: UUID, task_id: UUID, published: int, observed: dict
) -> None:
    request_id, root_message = UUID(root["requestId"]), UUID(root["messageId"])
    prior, successor = UUID(root["assignmentIds"][0]), UUID(observed["followup"]["successor"])
    async with fx.db() as db:
        room = fx.room_id
        req = (await db.scalars(select(RoomRequest).where(RoomRequest.room_id == room))).one()
        task = (await db.scalars(select(RoomTask).where(RoomTask.room_id == room))).one()
        assert (req.id, req.message_id, req.run_count, task.id) == (
            request_id,
            root_message,
            2,
            task_id,
        )
        source = await db.get_one(RoomAssignmentResult, result)
        assert (source.room_id, source.assignment_id, source.request_id) == (room, prior, req.id)
        assert source.was_room_safe or source.approved_receipt_id

        messages = {
            row.id: row
            for row in await db.scalars(select(RoomMessage).where(RoomMessage.room_id == room))
        }
        versions = {
            row.receipt_id: row
            for row in await db.scalars(
                select(RoomMessageVersion).where(RoomMessageVersion.room_id == room)
            )
        }
        assert len(messages) == len(versions) == 3
        original = messages[root_message]
        assert original.body == _ROOT
        assert original.current_version == 1
        assert versions[UUID(root["receiptId"])].body == _ROOT
        receipts = {
            row.id: row
            for row in await db.scalars(
                select(RoomCommandReceipt).where(RoomCommandReceipt.room_id == room)
            )
        }
        assert sorted(r.operation for r in receipts.values()) == sorted(
            ["room_post"] * 3 + ["room_followup"] + ["room_publish"] * published
        )
        posts = observed["posts"]
        assert len(posts) == 2
        for item, author, text in zip(
            posts, (fx.manager_id, fx.requester_id), (_PEER, _HUMAN), strict=True
        ):
            stored = receipts[UUID(item["receipt"])]
            row = messages[UUID(item["message"])]
            revision = versions[stored.id]
            assert (stored.command_id, stored.operation, stored.actor_user_id) == (
                UUID(item["command"]),
                "room_post",
                author,
            )
            assert (row.author_user_id, row.body, row.current_version, row.target_agent_ids) == (
                author,
                text,
                1,
                [],
            )
            assert (row.reply_to_message_id, row.reply_to_result_id, row.thread_id) == (
                None,
                result,
                original.thread_id,
            )
            assert (revision.message_id, revision.body, revision.version) == (row.id, text, 1)
            posted = (
                await db.scalars(
                    select(RoomEvent).where(
                        RoomEvent.room_id == room, RoomEvent.origin_id == stored.id
                    )
                )
            ).one()
            assert (posted.kind, posted.message_id, posted.request_id, posted.assignment_id) == (
                "message.posted",
                row.id,
                None,
                None,
            )

        followup = receipts[UUID(observed["followup"]["receipt"])]
        assert (followup.operation, followup.command_id, followup.actor_user_id) == (
            "room_followup",
            UUID(observed["followup"]["command"]),
            fx.requester_id,
        )
        sub = (await db.scalars(select(RoomSupplement).where(RoomSupplement.room_id == room))).one()
        assert (sub.receipt_id, sub.body, sub.placement, sub.task_id, sub.assignment_id) == (
            followup.id,
            _FOLLOWUP,
            "next_attempt",
            task_id,
            prior,
        )
        assignments = list(
            await db.scalars(
                select(RoomAssignment)
                .where(RoomAssignment.room_id == room)
                .order_by(RoomAssignment.attempt_no)
            )
        )
        assert [(a.id, a.is_current, a.supplement_id, a.attempt_no) for a in assignments] == [
            (prior, False, None, 1),
            (successor, True, sub.id, 2),
        ]
        assert all(
            (a.status, a.task_id, a.request_id, a.input_message_id, a.input_version)
            == ("completed", task_id, req.id, root_message, 1)
            for a in assignments
        )
        physical = (
            await db.execute(
                select(RoomAssignmentRun, ConversationRun)
                .join(ConversationRun, ConversationRun.id == RoomAssignmentRun.run_id)
                .where(RoomAssignmentRun.room_id == room)
                .order_by(RoomAssignmentRun.request_run_number)
            )
        ).all()
        assert [(link.assignment_id, link.turn_kind) for link, _ in physical] == [
            (prior, "requester"),
            (successor, "requester"),
        ]
        assert all(run.worker_instance_id and run.status == "completed" for _, run in physical)
        conversations = select(RoomExecutionBinding.conversation_id).where(
            RoomExecutionBinding.room_id == room
        )
        inputs = list(
            await db.scalars(
                select(ConversationRunInput).where(
                    ConversationRunInput.conversation_id.in_(conversations)
                )
            )
        )
        assert len(inputs) == 2
        claimed = {row.run_id: row for row in inputs}
        assert all(row.status == "claimed" for row in inputs)
        payloads = [str(claimed[link.run_id].input_payload) for link, _ in physical]
        assert _FOLLOWUP not in payloads[0]
        assert _FOLLOWUP in payloads[1]
        assert all(_PEER not in p and _HUMAN not in p for p in payloads)


async def verify_browser_result_reply(
    fixture: WorkFixture, stack: BrowserStack, server: BrowserServer, folder: Path
) -> dict[str, int]:
    sibling = await fixture.sibling_room()
    async with sibling.client() as requester:
        root = await accepted(post(sibling.room_id, _ROOT, sibling.agent_a), requester)
    [prior] = root["assignmentIds"]
    await _completed(sibling, UUID(prior))
    result, published = await _published_result(sibling, stack.api_bases[1], UUID(prior))
    async with sibling.db() as db:
        task_id = (await db.get_one(RoomAssignment, UUID(prior))).task_id
    with tempfile.TemporaryDirectory(dir=server.logs, prefix="result-reply-") as private:
        exchange = Path(private) / "exchange.json"
        state: dict[str, Any] = {
            "app_url": server.origin,
            "api_url": stack.api_bases[0],
            "second_api_url": stack.api_bases[1],
            "org_id": str(sibling.org_id),
            "room_id": str(sibling.room_id),
            "result_id": str(result),
            "message_id": root["messageId"],
            "assignment_id": prior,
            "request_id": root["requestId"],
            "task_id": str(task_id),
            "requester": sibling.identities.accounts["requester"],
            "peer": sibling.identities.accounts["manager"],
            "peer_text": _PEER,
            "human_text": _HUMAN,
            "instruction": _FOLLOWUP,
            "exchange": str(exchange),
            "evidence": str((folder / "r13-result-reply-browser.json").resolve()),
        }
        with tempfile.NamedTemporaryFile(mode="w", dir=private) as config:
            json.dump(state, config)
            config.flush()
            await asyncio.to_thread(
                command,
                "r13-result-reply-browser",
                ["node", str(Path(__file__).with_suffix(".mjs")), config.name],
                server.web,
                server.env,
                server.logs,
                timeout=300,
            )
        observed = json.loads(exchange.read_bytes())
    await _reconcile(sibling, root, result, task_id, published, observed)
    evidence = {
        "browser_commands": observed["commands"],
        "observations": observed["observations"],
        "peer_record_only_replies": 1,
        "requester_humans_only_replies": 1,
        "requester_followups": 1,
        "applied_acknowledgements": 1,
        "publications_by_requester": published,
        "requests": 1,
        "tasks": 1,
        "attempts": 2,
        "physical_runs": 2,
        "hidden_inputs": 2,
        "record_only_inputs": 0,
        "root_revisions": 1,
    }
    (folder / "r13-result-reply-browser.json").write_text(json.dumps(evidence, indent=2) + "\n")
    return evidence
