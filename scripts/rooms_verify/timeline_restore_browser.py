"""Exercise viewport restoration in a real browser against an existing nontrivial Room history."""

from pathlib import Path

from timeline_client import post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fixture: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    ids = []
    async with fixture.client("manager") as owner:
        for i in range(120):
            # Numbered synthetic rows with alternating heights. Each uses normal admission.
            body = f"위치 검토 {i + 1}\n" + "\n".join(["검토 기록"] * (1 + i % 7))
            result = await post(owner, fixture.room_id, body)
            ids.append(result["messageId"])
    return await browser_probe(fixture, stack, folder, "restore_browser", ids)
