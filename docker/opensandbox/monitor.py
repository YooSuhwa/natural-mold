"""On-demand, read-only Docker samples for Moldy's operator screen."""

from __future__ import annotations

import json
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from threading import Thread
from typing import Any

import docker
from docker.errors import DockerException

OUTPUT = Path("/run/moldy-sandbox")
CONTROL = Path("/run/moldy-control")
logger = logging.getLogger(__name__)


def _sample(client: Any, item: dict, label: str, previous: dict) -> dict:
    labels = item["Labels"]
    key = labels[label]
    result = {
        "id": key,
        "paused": item["State"] == "paused",
        "standby": labels.get("standby") == "true",
        "ephemeral": labels.get("kind") == "execute_in_skill",
        "cpu": None,
        "memory": None,
        "usage": None,
        "clock": time.monotonic_ns(),
    }
    if item["State"] == "running":
        try:
            stats = client.api.stats(item["Id"], stream=False, one_shot=True)
            result["memory"] = stats["memory_stats"]["usage"]
            used = stats["cpu_stats"]["cpu_usage"]["total_usage"]
            result["usage"] = used
            prior = previous.get(key)
            if prior and prior["usage"] is not None and used >= prior["usage"]:
                elapsed = result["clock"] - prior["clock"]
                result["cpu"] = round((used - prior["usage"]) * 100 / elapsed, 1)
        except (DockerException, OSError, KeyError, TypeError, ValueError) as exc:
            logger.debug("Sandbox sample unavailable: %s", type(exc).__name__)
    return result


def _monitor(project: str, label: str) -> None:
    client = docker.from_env(timeout=3)
    previous: dict = {}
    with ThreadPoolExecutor(max_workers=3) as workers:
        while True:
            try:
                if time.time() - (CONTROL / "probe").stat().st_mtime < 20:
                    containers = client.api.containers(
                        all=True, filters={"label": [label, "app=moldy"]}, trunc=False
                    )
                    items = [
                        item
                        for item in containers
                        if item["Labels"].get("moldy_project", project) == project
                    ]
                    rows = list(
                        workers.map(partial(_sample, client, label=label, previous=previous), items)
                    )
                    previous = {row["id"]: row for row in rows}
                    temp = OUTPUT / "metrics.tmp"
                    temp.write_text(json.dumps({"at": time.time(), "rows": rows}))
                    temp.replace(OUTPUT / "metrics.json")
                else:
                    previous = {}
            except FileNotFoundError:
                pass
            except (DockerException, OSError, KeyError, TypeError, ValueError) as exc:
                logger.warning("Sandbox metrics unavailable: %s", type(exc).__name__)
            time.sleep(3)


def start_monitor(label: str) -> None:
    project = os.getenv("MOLDY_SANDBOX_PROJECT")
    if project and CONTROL.is_dir() and OUTPUT.is_dir():
        Thread(target=_monitor, args=(project, label), daemon=True).start()
