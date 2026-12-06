"""Run an Office browser scenario through the production same-origin gateway."""

import asyncio
import json
import os
import shutil
import subprocess
import sys
import tempfile
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
from ag_ui_acceptance.processes import command
from timeline_browser_server import production_web

REPO = Path(__file__).resolve().parents[2]


async def _ready_response(client: httpx.AsyncClient, path: str) -> httpx.Response:
    # Docker Desktop can accept its published port before nginx has started serving.
    async with asyncio.timeout(30):
        while True:
            try:
                response = await client.get(path)
            except httpx.TransportError:
                pass
            else:
                if response.status_code not in (502, 503, 504):
                    return response.raise_for_status()
            await asyncio.sleep(0.25)


async def office_browser(
    scenario: str,
    probe: Path,
    output: Path,
    fixture: dict,
    *,
    browser_timeout: int = 180,
    stopped_api: str | None = None,
) -> dict:
    executable = shutil.which("docker")
    if executable is None:
        raise RuntimeError("Office browser acceptance requires Docker")
    port = os.environ["ROOMS_OFFICE_PORT"]
    origin = f"http://127.0.0.1:{port}"
    name = f"moldy-office-check-{uuid4().hex[:10]}"
    linux = sys.platform.startswith("linux")
    host = "127.0.0.1" if linux else "host.docker.internal"

    def docker(*args: str) -> None:
        subprocess.run(  # noqa: S603 -- the browser fixture supplies fixed Docker arguments
            [executable, *args], cwd=REPO, check=True, capture_output=True
        )

    gateways = [(name, port, os.environ["E2E_BACKEND_PORT"])]
    if stopped_api:
        stopped = urlsplit(stopped_api)
        if stopped.hostname != "127.0.0.1" or not stopped.port:
            raise ValueError("The stopped Rooms replica must belong to the local test stack")
        gateways.append(
            (name + "-stopped", os.environ["ROOMS_OFFICE_STOPPED_PORT"], str(stopped.port))
        )
    async with production_web() as web:
        with ExitStack() as cleanup:
            await asyncio.to_thread(
                docker, "build", "-f", "office/gateway/Dockerfile", "-t", name, "."
            )
            cleanup.callback(docker, "image", "rm", name)
            for container, published, upstream in gateways:
                network = (
                    ["--network", "host", "-e", f"MOLDY_LISTEN=127.0.0.1:{published}"]
                    if linux
                    else ["-p", f"127.0.0.1:{published}:8080"]
                )
                await asyncio.to_thread(
                    docker,
                    "run",
                    "-d",
                    "--rm",
                    "--name",
                    container,
                    *network,
                    "-e",
                    f"MOLDY_WEB_UPSTREAM={host}:{os.environ['E2E_FRONTEND_PORT']}",
                    "-e",
                    f"MOLDY_API_UPSTREAM={host}:{upstream}",
                    name,
                )
                cleanup.callback(docker, "stop", container)
                async with httpx.AsyncClient(
                    base_url=f"http://127.0.0.1:{published}", trust_env=False
                ) as client:
                    index = await _ready_response(client, "/office/")
                    if "/office/assets/" not in index.text:
                        raise AssertionError("The gateway must serve the built Office application")
                    await _ready_response(client, "/api/health")
            with tempfile.NamedTemporaryFile("w", dir=web.logs, suffix=".json") as private:
                json.dump({**fixture, "app_url": origin, "output": str(output)}, private)
                private.flush()
                await asyncio.to_thread(
                    command,
                    scenario,
                    ["node", str(probe), private.name],
                    web.web,
                    web.env,
                    web.logs,
                    timeout=browser_timeout,
                )
    return json.loads((output / f"{scenario}.json").read_bytes())
