import re
from typing import Any
from urllib.parse import urlsplit

from docker.errors import APIError, DockerException
from fastapi import HTTPException
from opensandbox_server.services.constants import SandboxErrorCodes
from requests.exceptions import RequestException


def can_rebind_sidecar(
    service: Any, sandbox_id: str, metadata: dict[str, str] | None, exc: HTTPException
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
        or exc.detail.get("code") != SandboxErrorCodes.CONTAINER_START_FAILED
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
