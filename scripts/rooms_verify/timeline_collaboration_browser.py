"""Observe a requester's choice, publication and final assignment in the product UI."""

import asyncio
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from ag_ui_acceptance.processes import command
from timeline_browser_server import production_web
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    async with production_web() as server:
        with TemporaryDirectory(dir=server.logs) as temporary:
            state = Path(temporary) / "state.json"
            evidence = folder / "browser.json"
            state.write_text(
                json.dumps(
                    {
                        "requester": fx.identities.accounts["requester"],
                        "room_id": str(fx.room_id),
                        "org_id": str(fx.org_id),
                        "private_agent": str(fx.agent_b),
                        "final_agent": str(fx.agent_c),
                        "app_url": server.origin,
                        "api_url": stack.api_bases[0],
                        "second_api_url": stack.api_bases[1],
                        "evidence": str(evidence),
                    }
                )
            )
            await asyncio.to_thread(
                command,
                "collaboration-browser",
                ["node", str(Path(__file__).with_suffix(".mjs")), str(state)],
                server.web,
                server.env,
                server.logs,
                timeout=330,
            )
            return json.loads(evidence.read_text())
