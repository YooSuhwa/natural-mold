"""Verify that the two replicas deliver private work notices to the original requester."""

import asyncio
from dataclasses import replace
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

from room_http import checked, revoke
from timeline_answer import ASK_MARKER, awaited_question
from timeline_client import command, command_input, post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    peer = replace(fx, api_base=stack.api_bases[1])
    room = fx.room_id
    async with (
        fx.client("requester") as user,
        peer.client("requester") as second,
        fx.client("manager") as manager,
    ):

        async def visible(client):
            result = (await checked(client, "GET", "/api/notifications", 200)).json()
            return [n for n in result["items"] if n["kind"].startswith("room.")]

        done = await post(user, room, "완료 알림 확인", recipient_ids=(fx.agent_a,))
        failed = await post(user, room, "E2E_ERROR", recipient_ids=(fx.agent_a,))
        asked = await post(user, room, ASK_MARKER, recipient_ids=(fx.agent_b,))
        wait, control = await awaited_question(
            fx, UUID(asked["messageId"]), user, UUID(asked["assignmentIds"][0])
        )
        async with asyncio.timeout(60):
            while True:
                rows = await visible(second)
                if {n["kind"] for n in rows} == {"room.completed", "room.failed", "room.question"}:
                    break
                await asyncio.sleep(0.5)
        if len(rows) != 3 or await visible(manager):
            raise AssertionError(
                "Work notices were duplicated or published to a different receiver"
            )
        by_kind = {n["kind"]: n for n in rows}
        for kind, root, item in (
            ("room.failed", failed, failed["assignmentIds"][0]),
            ("room.completed", done, done["assignmentIds"][0]),
            ("room.question", asked, str(wait["id"])),
        ):
            destination = parse_qs(urlsplit(by_kind[kind]["link"]).query)
            if destination != {
                "thread": [root["threadId"]],
                "msg": [root["messageId"]],
                "panel": ["assignment:" + root["assignmentIds"][0]],
                "item": [item],
                "notice": [by_kind[kind]["id"]],
            }:
                raise AssertionError("Notice destination did not identify the original work")
        completed = by_kind["room.completed"]
        await checked(
            second,
            "POST",
            f"/api/notifications/{completed['id']}/read",
            404,
            params={
                "room_id": str(room),
                "message_id": done["messageId"],
                "item_id": str(wait["id"]),
            },
        )
        ui = await browser_probe(
            fx,
            stack,
            folder,
            "work_notice_browser",
            [completed["id"], done["messageId"], done["assignmentIds"][0]],
        )
        read = await visible(second)
        if {n["id"] for n in read if n["read_at"]} != {completed["id"]}:
            raise AssertionError("Opening a finished attempt marked another notice")
        await command(
            user,
            room,
            command_input(
                room,
                "room_answer",
                uuid4(),
                assignmentId=asked["assignmentIds"][0],
                waitId=str(wait["id"]),
                answerToken=control["answer"]["answerToken"],
                answer={"kind": "text", "text": "검토를 마쳤어요"},
            ),
        )
        if any(n["kind"] == "room.question" for n in await visible(second)):
            raise AssertionError("An answered question remained actionable from the bell")
        await revoke(manager, fx.room_grant_id)
        if await visible(second):
            raise AssertionError("Revoked work continued to contribute notices")
    return {
        "completion": 1,
        "failure": 1,
        "question": 1,
        "manager": 0,
        "wrong_item_status": 404,
        "read": 1,
        "answered_question": 0,
        "revoked": 0,
        "browser": ui,
    }
