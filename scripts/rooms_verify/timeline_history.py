"""Read adjacent Room and thread pages across replicas using real membership grants."""

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from room_http import checked, revoke
from sqlalchemy import func, select
from timeline_client import command, command_input, post
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture

from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest


async def _row_counts(fixture: WorkFixture) -> list[int | None]:
    async with fixture.db() as db:
        return [
            await db.scalar(
                select(func.count()).select_from(model).where(model.room_id == fixture.room_id)
            )
            for model in (RoomEvent, RoomMessage, RoomCommandReceipt, RoomRequest, RoomAssignment)
        ]


async def verify(fixture: WorkFixture, stack: TimelineStack, _output: Path) -> dict:
    peer = replace(fixture, api_base=stack.api_bases[1])
    room = fixture.room_id
    history = f"/api/rooms/{room}/history"
    async with (
        fixture.client("manager") as owner,
        fixture.client("requester") as reader,
        peer.client("requester") as alternate,
        peer.client("outsider") as outsider,
    ):
        root = (await post(owner, room, "공동 요청"))["messageId"]
        other = (await post(owner, room, "별도 요청"))["messageId"]
        replies = []
        for i in range(5):
            row, _ = await command(
                owner,
                room,
                command_input(
                    room,
                    "room_post",
                    uuid4(),
                    text=f"검토 의견 {i}",
                    audience="humans",
                    recipientIds=[],
                    replyToMessageId=root,
                ),
            )
            replies.append(row["messageId"])
        params = {"thread": root, "around": replies[2], "limit": 1}
        center = (await checked(reader, "GET", history, 200, params=params)).json()
        if center["threadId"] != root or [m["id"] for m in center["messages"]] != [replies[2]]:
            raise AssertionError("Thread history did not center the requested visible reply")
        await command(
            owner,
            room,
            command_input(
                room,
                "room_post",
                uuid4(),
                text="고정 상한 이후",
                audience="humans",
                recipientIds=[],
                replyToMessageId=root,
            ),
        )
        before = await _row_counts(fixture)
        for direction, key, expected in (
            ("before", "nextCursor", [root, *replies[:2]]),
            ("after", "afterCursor", replies[3:]),
        ):
            turn = {"thread": root, direction: center[key]}
            page = (await checked(alternate, "GET", history, 200, params=turn)).json()
            if [m["id"] for m in page["messages"]] != expected:
                raise AssertionError("Page crossed a thread, direction or snapshot horizon")
            await checked(owner, "GET", history, 409, params=turn)
            await checked(alternate, "GET", history, 409, params={**turn, "thread": other})
            await checked(alternate, "GET", history, 409, params={direction: center[key]})
            await checked(outsider, "GET", history, 404, params=turn)
        await checked(
            alternate, "GET", history, 404, params={"thread": other, "around": replies[2]}
        )
        if before != await _row_counts(fixture):
            raise AssertionError("A history read changed durable Room work")
        await revoke(owner, fixture.room_grant_id)
        await checked(
            alternate, "GET", history, 404, params={"thread": root, "after": center["afterCursor"]}
        )
    return {
        "replicas": 2,
        "fixed_horizon": True,
        "directions": ["before", "after"],
        "cross_viewer_and_scope_rejected": True,
        "post_revocation_status": 404,
        "new_journal_message_receipt_request_assignment_rows": [0] * len(before),
    }
