"""Count this Compose installation's skill environments at Docker provisioning time."""

from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager
from functools import wraps
from pathlib import Path
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

if TYPE_CHECKING:
    from collections.abc import Callable, Iterator

_PENDING = Path("/var/lib/opensandbox/moldy-pending")


def _pending(directory: Path) -> set[str]:
    """Only a live provisioning thread can hold the reservation's kernel lock."""
    active = set()
    for path in directory.glob("*.pending"):
        with path.open("a") as entry:
            try:
                fcntl.flock(entry, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                active.add(path.stem)
            else:
                path.unlink()
    return active


@contextmanager
def reserve(
    sandbox_id: str,
    capacity: int,
    live: Callable[[], set[str]],
    directory: Path = _PENDING,
) -> Iterator[None]:
    # Keep the critical section short. Hold only our own reservation while
    # Docker starts the two containers. The SDK caller may already be gone.
    directory.mkdir(exist_ok=True)
    path = directory / f"{sandbox_id}.pending"
    with (directory / "gate").open("a") as gate:
        fcntl.flock(gate, fcntl.LOCK_EX)
        if len(_pending(directory) | live()) >= capacity:
            raise HTTPException(
                status_code=429,
                detail={"code": "MOLDY_CAPACITY", "message": "MOLDY_CAPACITY reached"},
            )
        with path.open("x") as entry:
            fcntl.flock(entry, fcntl.LOCK_EX)
            fcntl.flock(gate, fcntl.LOCK_UN)
            try:
                yield
            finally:
                fcntl.flock(gate, fcntl.LOCK_EX)
                path.unlink()


def limit_creation(id_label: str) -> Callable:
    def decorate(provision: Callable) -> Callable:
        @wraps(provision)
        def guarded(service: Any, sandbox_id: str, request: Any, *args: Any, **kwargs: Any) -> Any:
            metadata = request.metadata or {}
            project = os.environ.get("MOLDY_SANDBOX_PROJECT")
            if not project or metadata.get("app") != "moldy":
                return provision(service, sandbox_id, request, *args, **kwargs)
            request = request.model_copy(
                update={"metadata": {**metadata, "moldy_project": project}}
            )
            limit = int(os.environ["MOLDY_SANDBOX_LIMIT"])
            try:
                document = json.loads(Path("/run/moldy-control/settings.json").read_bytes())
            except FileNotFoundError:
                document = {}
            policy = document.get("policy")
            if policy is not None:
                if not policy["enabled"]:
                    raise HTTPException(status_code=503, detail="Sandbox execution disabled")
                limit = policy["max_count"]
                if type(limit) is not int or limit < 0:
                    raise ValueError("Invalid sandbox limit")
            if not limit:
                return provision(service, sandbox_id, request, *args, **kwargs)

            def live() -> set[str]:
                summaries = service.docker_client.api.containers(
                    all=True, filters={"label": [id_label, "app=moldy"]}, trunc=False
                )
                # Count legacy unlabelled workspaces conservatively on upgrade.
                return {
                    item["Labels"][id_label]
                    for item in summaries
                    if item["Labels"].get("moldy_project", project) == project
                }

            # Speculative work must leave one slot for foreground callers.
            standby = metadata.get("standby") == "true"
            with reserve(sandbox_id, limit - int(standby), live):
                return provision(service, sandbox_id, request, *args, **kwargs)

        return guarded

    return decorate
