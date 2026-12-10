"""Exercise the published result's handoff control as the requester and a room manager."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import UUID

from ag_ui_acceptance.processes import command
from timeline_browser_server import production_web
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def submit_from_card(
    fx: WorkFixture,
    stack: TimelineStack,
    folder: Path,
    predecessor: UUID,
    result: UUID,
    *,
    team_lead: bool = False,
) -> dict:
    async with production_web() as server:
        with TemporaryDirectory(dir=server.logs) as temp:
            state = Path(temp) / "state.json"
            payload = Path(temp) / "command.json"
            state.write_text(
                json.dumps(
                    {
                        "requester": fx.identities.accounts["requester"],
                        "manager": fx.identities.accounts["manager"],
                        "room_id": str(fx.room_id),
                        "org_id": str(fx.org_id),
                        "app_url": server.origin,
                        "api_url": stack.api_bases[0],
                        "second_api_url": stack.api_bases[1],
                        "from": str(predecessor),
                        "team_lead": team_lead,
                        "agent": str(fx.agent_c),
                        "result": str(result),
                        "payload": str(payload),
                        "evidence": str(folder / "browser.json"),
                    }
                )
            )
            await asyncio.to_thread(
                command,
                "handoff-browser",
                ["node", str(Path(__file__).with_suffix(".mjs")), str(state)],
                server.web,
                server.env,
                server.logs,
                timeout=200,
            )
            return json.loads(payload.read_text())


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    from timeline_handoff import verify as verify_handoff

    return await verify_handoff(fx, stack, folder, browser=True)
