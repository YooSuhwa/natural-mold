"""Check builder return ownership and stale Room requests across independently served APIs."""

# ruff: noqa: S101 -- assertions describe the product acceptance gate.
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

from app.models.room_work import RoomAssignment
from room_http import checked
from sqlalchemy import select
from timeline_client import command, command_input
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, _folder: Path) -> dict:
    room = fx.room_id
    peer = replace(fx, api_base=stack.api_bases[1])
    async with fx.client("requester") as author, peer.client("manager") as manager:

        async def open_session(text: str) -> tuple[str, dict]:
            source, _ = await command(
                author,
                room,
                command_input(room, "room_post", uuid4(), text=text, requestAgent=True),
            )
            start = {
                "user_request": "새 담당자를 만들어 주세요",
                "client_request_id": str(uuid4()),
                "room_origin": {"room_id": str(room), "task_id": source["taskId"]},
            }
            opened = (await checked(manager, "POST", "/api/builder", 201, json=start)).json()
            replay = (await checked(manager, "POST", "/api/builder", 201, json=start)).json()
            assert opened["id"] == replay["id"] and opened["has_room_return"]
            path = f"/api/builder/{opened['id']}/room-return"
            await checked(author, "GET", path, 404)
            target = (await checked(manager, "GET", path, 200)).json()
            assert target["open"] and not target["own_request"]
            assert target["message_id"] == source["messageId"] and target["message"] == text
            return path, source

        canceled_path, canceled = await open_session("담당자 초대 전 취소할 작업")
        active_path, active = await open_session("룸 보관 전 요청한 작업")
        await command(
            author,
            room,
            command_input(
                room, "room_close_request", uuid4(), taskId=canceled["taskId"], decision="cancel"
            ),
        )
        assert not (await checked(manager, "GET", canceled_path, 200)).json()["open"]
        await checked(manager, "POST", f"/api/rooms/{room}/archive", 200)
        assert not (await checked(manager, "GET", active_path, 200)).json()["open"]
        async with fx.db() as db:
            assert not await db.scalar(
                select(RoomAssignment.id).where(
                    RoomAssignment.task_id.in_([UUID(canceled["taskId"]), UUID(active["taskId"])])
                )
            )
    return {
        "private_sessions": 2,
        "other_user_status": 404,
        "canceled_open": False,
        "archived_open": False,
        "assignments": 0,
    }
