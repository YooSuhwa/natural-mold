"""Open a real Office roster and its recipient-specific Rooms detail through one gateway."""

from pathlib import Path
from uuid import UUID

from room_http import checked
from timeline_answer import ASK_MARKER, awaited_question
from timeline_client import post
from timeline_office_gateway import office_browser
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, output: Path) -> dict:
    label = "오피스 업무 경로 확인 " + ASK_MARKER
    async with fx.client("requester") as owner, fx.client("manager") as manager:
        receipt = await post(owner, fx.room_id, label, recipient_ids=(fx.agent_b,))
        (assignment,) = receipt["assignmentIds"]
        await awaited_question(fx, UUID(receipt["messageId"]), owner, UUID(assignment))
        route = f"/api/rooms/{fx.room_id}/assignments?active=true"
        for client, detail in ((owner, True), (manager, False)):
            result = await checked(client, "GET", route, 200)
            (item,) = [
                item for item in result.json()["items"] if item["assignment_id"] == assignment
            ]
            if item["detail_allowed"] is not detail or item["message_label"] != label:
                raise AssertionError("The active assignment must retain its role-specific detail")
    async with fx.client("outsider") as outsider:
        await checked(outsider, "GET", route, 404)

    return await office_browser(
        "office-roster",
        Path(__file__).with_suffix(".mjs"),
        output,
        {
            "room_id": str(fx.room_id),
            "org_id": str(fx.org_id),
            "assignment": assignment,
            "label": label,
            "accounts": {role: fx.identities.accounts[role] for role in ("requester", "manager")},
        },
    )
