"""Observe two real peer exchanges across a mobile disconnect and a desktop refresh."""

import asyncio
import json
import tempfile
from pathlib import Path

from ag_ui_acceptance.processes import command
from timeline_browser_server import production_web
from timeline_peer_parallel import verify as verify_parallel
from timeline_stack import TimelineStack
from work_fixtures import WorkFixture


async def verify(fx: WorkFixture, stack: TimelineStack, folder: Path) -> dict:
    async with production_web() as server:
        with tempfile.TemporaryDirectory(dir=server.logs) as directory:
            private = Path(directory)
            barrier = stack.logs / "observations" / "hold-browser-peer"
            ready, state = private / "ready", private / "state.json"
            barrier.touch(mode=0o600, exist_ok=False)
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
                        "ready": str(ready),
                        "barrier": str(barrier),
                        "evidence": str(folder / "peer-browser.json"),
                    }
                )
            )
            browser = asyncio.create_task(
                asyncio.to_thread(
                    command,
                    "peer-parallel-browser",
                    ["node", str(Path(__file__).with_suffix(".mjs")), str(state)],
                    server.web,
                    server.env,
                    server.logs,
                    timeout=360,
                )
            )
            try:
                for _ in range(120):
                    if browser.done():
                        await browser
                        raise AssertionError("Browser exited before opening the Room")
                    if ready.exists():
                        break
                    await asyncio.sleep(1)
                else:
                    raise TimeoutError("Both browser sessions must open their Room")
                evidence, _ = await asyncio.gather(
                    verify_parallel(fx, stack, folder), browser
                )
                evidence["browser"] = json.loads(
                    (folder / "peer-browser.json").read_text()
                )
                return evidence
            finally:
                barrier.unlink(missing_ok=True)
                await browser
