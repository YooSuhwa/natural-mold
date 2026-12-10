"""Navigate between two real rooms while each has a different scroll position and thread."""

from pathlib import Path

from timeline_client import post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    sibling = await fx.sibling_room()
    ids = []
    async with fx.client("manager") as manager:
        for f in (fx, sibling):
            for index in range(32):
                entry = await post(
                    manager, f.room_id, f"검토 의견 {index + 1}\n" + "중간 위치 기록\n" * 4
                )
                if index == 12:
                    ids.append(entry["messageId"])
    return await browser_probe(
        fx, stack, folder, "panel_return_browser", [str(sibling.room_id), *ids]
    )
