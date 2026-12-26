import re
from typing import Protocol
from urllib.parse import urlsplit

from docker.errors import APIError, DockerException
from fastapi import HTTPException
from requests.exceptions import RequestException


class SidecarInventory(Protocol):
    def _get_egress_sidecars(self, sandbox_id: str) -> list[object]: ...


def can_rebind_sidecar(
    service: SidecarInventory,
    sandbox_id: str,
    metadata: dict[str, str] | None,
    exc: HTTPException,
    start_failed_code: str,
) -> bool:
    if (
        not metadata
        or metadata.get("app") != "moldy"
        or metadata.get("kind") != "skill_evaluation_agent"
    ):
        return False
    cause = exc.__cause__
    if (
        exc.status_code != 500
        or not isinstance(exc.detail, dict)
        or exc.detail.get("code") != start_failed_code
        or exc.detail.get("message") != "Egress sidecar container failed to start."
        or not isinstance(cause, APIError)
        or cause.response is None
        or cause.status_code != 500
    ):
        return False
    path = urlsplit(cause.response.url or "").path
    if not re.fullmatch(r"(?:/v\d+\.\d+)?/containers/[^/]+/start", path):
        return False
    message = str(cause.explanation).lower()
    if "bind: address already in use" not in message and "port is already allocated" not in message:
        return False
    try:
        return service._get_egress_sidecars(sandbox_id) == []
    except (DockerException, RequestException):
        return False
