"""Check directed Room notices, replay, exact destination and revocation across replicas."""

from dataclasses import replace
from pathlib import Path
from uuid import uuid4

from room_http import checked, revoke
from timeline_client import command, command_input, post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    peer = replace(fx, api_base=stack.api_bases[1])
    room = fx.room_id
    base = "/api/notifications"
    async with fx.client("manager") as owner, peer.client("requester") as reader:

        async def count():
            res = (await checked(reader, "GET", base + "/unread-count", 200)).json()
            return res["total"], res["by_org"].get(str(fx.org_id), 0)

        async def notices():
            return [
                n
                for n in (await checked(reader, "GET", base, 200, params={"limit": 20})).json()[
                    "items"
                ]
                if n["kind"] == "room.mentioned"
            ]

        sibling = await fx.sibling_room()
        sibling_message = (await post(owner, sibling.room_id, "다른 룸에서 보던 글"))["messageId"]
        before = await count()
        thread = (await post(owner, room, "알림이 연결된 원 요청"))["messageId"]
        ids = []
        for index in range(3):
            material = command_input(
                room,
                "room_post",
                uuid4(),
                text=f"멘션 검토 의견 {index}",
                replyToMessageId=thread,
                recipientIds=[{"kind": "user", "id": str(fx.requester_id)}],
            )
            notice, _ = await command(owner, room, material)
            replay, _ = await command(owner, room, material)
            if notice["messageId"] != replay["messageId"]:
                raise AssertionError("A repeated post created another mention")
            ids.append(notice["messageId"])
        visible = await notices()
        if len(visible) != 3 or await count() != (before[0] + 3, before[1] + 3):
            raise AssertionError(("Mention counts diverged", len(visible), await count(), before))
        first, second, third = [
            next(n for n in visible if "msg=" + mid in n["link"])["id"] for mid in ids
        ]
        await checked(
            reader,
            "POST",
            f"{base}/{first}/read",
            404,
            params={"room_id": str(room), "message_id": ids[1]},
        )
        await command(
            owner,
            room,
            command_input(room, "room_delete", uuid4(), messageId=ids[2], expectedVersion=1),
        )
        visible = await notices()
        if {n["id"] for n in visible} != {first, second} or await count() != (
            before[0] + 2,
            before[1] + 2,
        ):
            raise AssertionError("Withdrawn mention survived recipient filtering")
        ui = await browser_probe(
            fx,
            stack,
            folder,
            "mention_browser",
            [first, ids[0], second, thread, ids[2], third, str(sibling.room_id), sibling_message],
        )
        after = await notices()
        if {n["id"] for n in after if n["read_at"] is not None} != {first} or await count() != (
            before[0] + 1,
            before[1] + 1,
        ):
            raise AssertionError("Opening a mention marked an unrelated notice")
        await revoke(owner, fx.room_grant_id)
        if await notices() or await count() != before:
            raise AssertionError("Revoked mentions survived notification list or badge")
        await checked(
            reader,
            "POST",
            f"{base}/{second}/read",
            404,
            params={"room_id": str(room), "message_id": ids[1]},
        )
    return {
        "created_messages": 3,
        "receipts_replayed": 3,
        "withdrawn_hidden": 1,
        "opened_read": 1,
        "other_unread": 1,
        "revoked_notices": 0,
        "browser": ui,
    }
