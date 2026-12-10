"""Withdraw the viewer's room membership while two protected browser panels are mounted."""

from pathlib import Path

from timeline_client import post
from timeline_read_browser import browser_probe
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    other = await fx.sibling_room()
    async with fx.client("requester") as requester, fx.client("manager") as manager:
        assignment = await post(
            requester, fx.room_id, "배정 내용 검토", recipient_ids=(fx.agent_a,)
        )
        sibling = await post(manager, other.room_id, "다른 룸의 기록")
    return await browser_probe(
        fx,
        stack,
        folder,
        "panel_revocation_browser",
        [
            fx.room_grant_id,
            assignment["messageId"],
            assignment["assignmentIds"][0],
            str(other.room_id),
            sibling["messageId"],
        ],
        include_manager=True,
    )
