"""Open a real Office roster and its recipient-specific Rooms detail through one gateway."""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from uuid import UUID, uuid4

from ag_ui_acceptance.processes import command
from room_http import checked
from timeline_answer import ASK_MARKER, awaited_question
from timeline_browser_server import production_web
from timeline_client import post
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
                item
                for item in result.json()["items"]
                if item["assignment_id"] == assignment
            ]
            assert item["detail_allowed"] is detail and item["message_label"] == label
    async with fx.client("outsider") as outsider:
        await checked(outsider, "GET", route, 404)

    repo = Path(__file__).resolve().parents[2]
    port = os.environ["ROOMS_OFFICE_PORT"]
    origin = f"http://127.0.0.1:{port}"
    name = f"moldy-office-check-{uuid4().hex[:10]}"
    linux = sys.platform.startswith("linux")
    host = "127.0.0.1" if linux else "host.docker.internal"
    network = (
        ["--network", "host", "-e", f"MOLDY_LISTEN=127.0.0.1:{port}"]
        if linux
        else [
            "-p",
            f"127.0.0.1:{port}:8080",
        ]
    )
    async with production_web() as web:
        with (
            ExitStack() as cleanup,
            tempfile.NamedTemporaryFile("w", suffix=".json") as private,
        ):

            def docker(*args):
                subprocess.run(
                    ["docker", *args], cwd=repo, check=True, capture_output=True
                )

            await asyncio.to_thread(
                docker, "build", "-f", "office/gateway/Dockerfile", "-t", name, "."
            )
            cleanup.callback(docker, "image", "rm", name)
            await asyncio.to_thread(
                docker,
                "run",
                "-d",
                "--rm",
                "--name",
                name,
                *network,
                "-e",
                f"MOLDY_WEB_UPSTREAM={host}:{os.environ['E2E_FRONTEND_PORT']}",
                "-e",
                f"MOLDY_API_UPSTREAM={host}:{os.environ['E2E_BACKEND_PORT']}",
                name,
            )
            cleanup.callback(docker, "stop", name)
            json.dump(
                {
                    "app_url": origin,
                    "room_id": str(fx.room_id),
                    "org_id": str(fx.org_id),
                    "assignment": assignment,
                    "label": label,
                    "output": str(output),
                    "accounts": {
                        role: fx.identities.accounts[role]
                        for role in ("requester", "manager")
                    },
                },
                private,
            )
            private.flush()
            await asyncio.to_thread(
                command,
                "office-roster",
                [
                    "node",
                    str(Path(__file__).with_suffix(".mjs")),
                    private.name,
                ],
                web.web,
                web.env,
                web.logs,
                timeout=180,
            )
    return json.loads((output / "office-roster.json").read_bytes())
