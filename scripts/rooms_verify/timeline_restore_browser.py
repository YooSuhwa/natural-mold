"""Exercise viewport restoration in a real browser against an existing nontrivial Room history."""

from io import BytesIO
from pathlib import Path
from uuid import uuid4

from PIL import Image
from room_http import checked
from timeline_client import command, command_input, post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fixture: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    return await verify_size(fixture, stack, folder, 640)


async def verify_size(fixture: WorkFixture, stack: TimelineStack, folder: Path, count: int) -> dict:
    with BytesIO() as image:
        Image.new("RGB", (32, 32), "teal").save(image, format="PNG")
        async with fixture.client("manager") as owner:
            await checked(
                owner,
                "POST",
                "/api/auth/me/avatar-image",
                200,
                files={"file": ("member.png", image.getvalue(), "image/png")},
            )
    ids: list[str] = []
    root = count // 2 - 39
    # Populate through the product post command, one request at a time without observers.
    for start in range(0, count, 250):
        async with fixture.client("manager") as owner:
            for i in range(start, min(start + 250, count)):
                body = f"위치 검토 {i + 1}\n" + "\n".join(["검토 기록"] * (1 + i % 7))
                if i == count // 2 - 2:
                    async with fixture.client("requester") as user:
                        row = await post(
                            user,
                            fixture.room_id,
                            "E2E_ASK_USER_TEXT",
                            recipient_ids=(fixture.agent_b,),
                        )
                elif root < i <= root + 76:
                    row, _ = await command(
                        owner,
                        fixture.room_id,
                        command_input(
                            fixture.room_id,
                            "room_post",
                            uuid4(),
                            text=body,
                            audience="humans",
                            recipientIds=[],
                            replyToMessageId=ids[root],
                        ),
                    )
                else:
                    row = await post(owner, fixture.room_id, body)
                ids.append(row["messageId"])
        print(f"Prepared {len(ids)} of {count} synthetic Room rows", flush=True)
    return await browser_probe(fixture, stack, folder, "restore_browser", ids)
