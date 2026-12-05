"""Customize the same two employees in two real rooms using the studio editor."""

from pathlib import Path

from room_http import roster
from timeline_office_gateway import office_browser
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, output: Path) -> dict:
    sibling = await fx.sibling_room()
    agents = [str(fx.agent_a), str(fx.agent_b), str(fx.agent_c)]
    async with fx.client("manager") as manager:
        primary_roster = await roster(manager, str(fx.room_id))
        sibling_roster = await roster(manager, str(sibling.room_id))
    names = {row["agent_id"]: row["display_name"] for row in primary_roster["agents"]}
    if set(agents) != names.keys() or set(agents) != {
        row["agent_id"] for row in sibling_roster["agents"]
    }:
        raise AssertionError("Both studio rooms must contain the same three real agents")
    return await office_browser(
        "office-appearance",
        Path(__file__).with_name("office_appearance_browser.mjs"),
        output,
        {
            "room_id": str(fx.room_id),
            "sibling_room_id": str(sibling.room_id),
            "room_grant_id": fx.room_grant_id,
            "sibling_room_grant_id": sibling.room_grant_id,
            "org_id": str(fx.org_id),
            "agent_ids": agents,
            "agent_names": names,
            "accounts": {
                role: fx.identities.accounts[role] for role in ("manager", "requester", "outsider")
            },
        },
        browser_timeout=600,
    )
