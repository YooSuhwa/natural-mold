"""Replay an actual worker approval at the last applied cursor on another replica."""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import TYPE_CHECKING, Any
from uuid import UUID, uuid4

from app.conversation_gate.policy import read_room_publication_policy
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_work import RoomAssignment, RoomRequest
from app.models.room_work_execution import RoomAssignmentRun
from app.models.token_usage import TokenUsage
from room_http import checked
from sqlalchemy import select
from timeline_client import command, command_input, observe, post
from timeline_faults_membership import _applied, _marker, _snapshot
from work_approval import APPROVE, PHYSICAL, _observe, _path, _visible, _wait

if TYPE_CHECKING:
    from timeline_stack import TimelineStack
    from work_fixtures import WorkFixture


async def _pending_item(
    fx: WorkFixture, assignment: UUID, native_id: UUID, *, reason: str
) -> dict[str, Any]:
    # The worker has reached a durable interrupt. The publisher may still need to
    # process the committed wait before we append the public end-of-replay marker.
    origin = "approval" if reason == "approval" else "wait"
    async with asyncio.timeout(60):
        while True:
            async with fx.db() as db:
                event = (
                    await db.scalars(
                        select(RoomEvent).where(
                            RoomEvent.room_id == fx.room_id,
                            RoomEvent.assignment_id == assignment,
                            RoomEvent.kind == f"{origin}.status",
                            RoomEvent.origin_kind == origin,
                        )
                    )
                ).one_or_none()
                waiting = await db.scalar(
                    select(RoomEvent.id)
                    .where(
                        RoomEvent.room_id == fx.room_id,
                        RoomEvent.assignment_id == assignment,
                        RoomEvent.kind == "assignment.status",
                        RoomEvent.audience == "room",
                        RoomEvent.status == "waiting",
                    )
                    .limit(1)
                )
                if event and waiting:
                    if (
                        event.origin_id != native_id
                        or event.recipient_user_id != fx.requester_id
                        or event.audience != "requester"
                        or event.status != "pending"
                        or event.object_version != 1
                        or event.wait_reason != reason
                    ):
                        raise AssertionError(
                            "The journal disagrees with the pending worker wait"
                        )
                    return {
                        "id": str(event.origin_id),
                        "assignmentId": str(event.assignment_id),
                        "kind": "wait",
                        "waitReason": reason,
                        "canDecide": True,
                        "status": event.status,
                        "version": event.object_version,
                    }
            await asyncio.sleep(0.2)


async def _work(fx: WorkFixture) -> tuple[frozenset[UUID], ...]:
    identities: list[frozenset[UUID]] = []
    async with fx.db() as db:
        for model in (
            RoomCommandReceipt,
            RoomRequest,
            RoomAssignment,
            RoomAssignmentRun,
            TokenUsage,
        ):
            ids = await db.scalars(select(model.id).where(model.room_id == fx.room_id))
            identities.append(frozenset(ids))
    return tuple(identities)


async def _terminal(
    fx: WorkFixture, stack: TimelineStack, expected: dict, *, status: str, version: int
) -> None:
    """Compare the last emitted version to the committed terminal transition after resume."""
    item = {**expected, "version": version, "status": status}
    del item["canDecide"]
    other = replace(fx, api_base=stack.api_bases[1])
    async with (
        fx.client("requester") as requester,
        other.client("requester") as restored,
        other.client("manager") as manager,
        asyncio.timeout(45),
    ):
        while True:
            async with fx.db() as db:
                event = (
                    await db.scalars(
                        select(RoomEvent).where(
                            RoomEvent.room_id == fx.room_id,
                            RoomEvent.origin_id == UUID(item["id"]),
                            RoomEvent.object_version == version,
                            RoomEvent.status == status,
                            RoomEvent.audience == "requester",
                            RoomEvent.recipient_user_id == fx.requester_id,
                        )
                    )
                ).one_or_none()
            if event:
                break
            await asyncio.sleep(0.2)
        for user in (requester, restored):
            _check_items((await _snapshot(user, fx.room_id))["items"], item)
        _check_items((await _snapshot(manager, fx.room_id))["items"], None)


def _wait_item(frame: dict) -> bool:
    return (
        frame.get("name") == "moldy.room.item"
        and frame["value"]["item"]["kind"] == "wait"
    )


def _check_items(items: list[dict], expected: dict | None) -> None:
    values = [
        {k: v for k, v in item.items() if v is not None}
        for item in items
        if item["kind"] == "wait"
    ]
    if values != ([expected] if expected else []):
        fields = [
            {
                key
                for key in value.keys() | (expected or {}).keys()
                if value.get(key) != (expected or {}).get(key)
            }
            for value in values
        ]
        raise AssertionError(
            f"Expected {int(expected is not None)} wait item(s), received {len(values)}. Differing fields: {fields}"
        )


async def _cursors(fx: WorkFixture, stack: TimelineStack) -> tuple[str, str]:
    async with fx.db() as db:
        policy = await read_room_publication_policy(db, fx.tenant_id)
        if policy.surface != "room_text" or policy.mode != "off" or policy.minimums:
            raise AssertionError(
                "The live interactive fault case requires its designated off policy"
            )
    other = replace(fx, api_base=stack.api_bases[1])
    async with fx.client("requester") as requester, other.client("manager") as member:
        start, public = await asyncio.gather(
            _snapshot(requester, fx.room_id), _snapshot(member, fx.room_id)
        )
        return start["cursor"], public["cursor"]


async def _replay(
    fx: WorkFixture,
    stack: TimelineStack,
    cursors: tuple[str, str],
    expected: dict,
    private: tuple[str, ...],
) -> dict:
    room = fx.room_id
    second = replace(fx, api_base=stack.api_bases[1])
    async with (
        fx.client("requester") as first,
        second.client("requester") as requester,
        second.client("manager") as manager,
    ):
        marker = _marker("공개 재생 확인")
        await post(first, room, marker)
        before = await _work(fx)
        if [len(ids) for ids in before[:4]] != [2, 1, 1, 1]:
            raise AssertionError(
                "Expected two posts, one admitted request and one paused run"
            )
        async with observe(first, room, after=cursors[0]) as partial:
            event = await partial.read_until(_wait_item)
            _check_items([event["value"]["item"]], expected)
            if partial.cursor is None:
                raise AssertionError(
                    "Missing applied cursor before the interrupted wait"
                )
            previous = partial.cursor
        async with (
            observe(requester, room, after=previous) as replay,
            observe(manager, room, after=cursors[1]) as public,
        ):
            await asyncio.gather(_applied(replay, marker), _applied(public, marker))
            _check_items(
                [e["value"]["item"] for e in replay.received if _wait_item(e)], expected
            )
            _check_items(
                [e["value"]["item"] for e in public.received if _wait_item(e)], None
            )
            # A later public barrier proves both readers drained the same durable prefix.
            peer_view = await _snapshot(manager, room)
            _check_items(peer_view["items"], None)
            assignment = (
                f"/api/rooms/{room}/assignments/{expected['assignmentId']}/snapshot"
            )
            await checked(manager, "GET", assignment, 404)
            for client in (first, requester):
                _check_items((await _snapshot(client, room))["items"], expected)
                details = (await checked(client, "GET", assignment, 200)).json()
                detail = [item.copy() for item in details["items"]]
                for item in detail:
                    if item["id"] != expected["id"]:
                        continue
                    if expected["waitReason"] == "question":
                        answer = item.pop("answer")
                        if answer["kind"] != "text" or not answer["answerToken"]:
                            raise AssertionError(
                                "The private native question is not actionable"
                            )
                    elif item.pop("approval") != {
                        "approvalId": item["id"],
                        "tool": "current_datetime",
                        "decisions": ["approve", "reject"],
                    }:
                        raise AssertionError(
                            "The clock approval changed its bound action"
                        )
                _check_items(detail, expected)
            public_cards = peer_view["assignments"]
            if len(public_cards) != 1 or not (
                public_cards[0]["id"] == expected["assignmentId"]
                and public_cards[0]["status"] == "waiting"
                and not public_cards[0].get("waitReason")
                and not public_cards[0]["detailAllowed"]
            ):
                raise AssertionError(
                    "Another member did not see the coarse assignment status"
                )
            wire = json.dumps([public.received, peer_view], ensure_ascii=False)
            if any(value in wire for value in (expected["id"], *private)):
                raise AssertionError("Private wait data reached another member")
            checked_streams = await stack.verify_transcripts(
                [partial.received, replay.received, public.received]
            )
        if await _work(fx) != before:
            raise AssertionError(
                "Replaying the wait created another command, run or charge"
            )
    return {
        "private_pending_versions": 1,
        "public_pending_versions": 0,
        "requester_snapshot_replicas": 2,
        "sdk_transcripts": checked_streams,
        "additional_work_or_billing_during_replay": 0,
        "policy": "off",
    }


async def verify_question_replay(fx: WorkFixture, stack: TimelineStack) -> dict:
    from timeline_answer import ASK_MARKER, awaited_question, verify_resumption

    cursors = await _cursors(fx, stack)
    second = replace(fx, api_base=stack.api_bases[1])
    async with second.client("requester") as user:
        sent = await post(user, fx.room_id, ASK_MARKER, recipient_ids=(fx.agent_b,))
        message = UUID(sent["messageId"])
        assignment = UUID(sent["assignmentIds"][0])
        wait, item = await awaited_question(fx, message, user, assignment)
        private = item["answer"]
        expected = await _pending_item(fx, assignment, wait["id"], reason="question")
        checked_replay = await _replay(
            fx,
            stack,
            cursors,
            expected,
            (
                str(wait["run_id"]),
                str(wait["conversation_id"]),
                private["prompt"],
                private["answerToken"],
            ),
        )
        answer = _marker("다음 단계까지 정중한 톤으로 부탁합니다")
        decision = command_input(
            fx.room_id,
            "room_answer",
            uuid4(),
            assignmentId=str(assignment),
            waitId=str(wait["id"]),
            answerToken=private["answerToken"],
            answer={"kind": "text", "text": answer},
        )
        receipt, _ = await command(user, fx.room_id, decision)
        physical = await verify_resumption(fx, message, wait, answer)
        await _terminal(fx, stack, expected, status="resumed", version=3)
        repeated, _ = await command(user, fx.room_id, decision)
        if repeated != receipt:
            raise AssertionError(
                "The same native question answer returned a different receipt"
            )
        return {**checked_replay, **physical, "answer_retries": 1}


async def verify_approval(fx: WorkFixture, stack: TimelineStack) -> dict:
    from timeline_answer import observe_protected_worker
    from timeline_clock_agent import create_clock_agent
    from timeline_clock_followup import (
        clock_steer_enabled,
        verify_applied,
        verify_pending,
    )

    agent = await create_clock_agent(fx)
    second = replace(fx, api_base=stack.api_bases[1])
    async with clock_steer_enabled(fx), second.client("requester") as requester:
        cursors = await _cursors(fx, stack)
        sent = await post(
            requester, fx.room_id, "E2E_ROOM_CLOCK_APPROVAL", recipient_ids=(agent,)
        )
        message = UUID(sent["messageId"])
        wait = await observe_protected_worker(fx, message, 1, _wait(fx, message, agent))
        expected = await _pending_item(
            fx, wait["assignment"], wait["approval"], reason="approval"
        )
        async with (
            fx.client("manager") as room_owner,
            fx.client("outsider") as outsider,
        ):
            allowed, other, outside = await asyncio.gather(
                _visible(requester), _visible(room_owner), _visible(outsider)
            )
            approval = str(wait["approval"])
            if approval in other or approval in outside or approval not in allowed:
                raise AssertionError(
                    "The native approval did not belong only to the requester"
                )
            (action,) = allowed[approval]["actions"]
            if action != {
                "name": "current_datetime",
                "args": None,
                "description": None,
                "allowed_decisions": ["approve", "reject"],
            }:
                raise AssertionError(
                    "The approved clock may only acknowledge a no-argument request"
                )
            await checked(room_owner, "POST", _path(wait), 404, json=APPROVE)
            await checked(outsider, "POST", _path(wait), 404, json=APPROVE)
        checked_replay = await _replay(
            fx,
            stack,
            cursors,
            expected,
            (
                str(wait["interrupt_id"]),
                str(wait["run_id"]),
                str(wait["conversation_id"]),
                "current_datetime",
            ),
        )
        held = await verify_pending(
            fx, stack, requester, message, wait["assignment"], wait
        )
        await checked(requester, "POST", _path(wait), 200, json=APPROVE)
        parent, child = await observe_protected_worker(
            fx,
            message,
            2,
            _observe(
                fx,
                PHYSICAL,
                message,
                "one completed native clock approval resume",
                lambda rows: (
                    len(rows) == 2 and rows[1]["observed_status"] == "completed"
                ),
            ),
        )
        if (
            child["parent_run_id"] != parent["run_id"]
            or parent["run_id"] != wait["run_id"]
            or not (child["command_cleared"] and child["worker_instance_id"])
        ):
            raise AssertionError(
                "The clock approval did not resume its own interrupted worker run"
            )
        await _terminal(fx, stack, expected, status="approved", version=2)
        held_result = await verify_applied(fx, stack, held, child["run_id"])
        return {
            **checked_replay,
            "decision_status": 200,
            "physical_resumes": 1,
            "followup": held_result,
        }
