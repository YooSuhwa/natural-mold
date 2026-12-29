"""What the worker, agentgateway and the authorization server agree on."""

from __future__ import annotations

import re
from enum import StrEnum
from typing import Final
from urllib.parse import urlsplit

from app.outbound.hosts import normalize_host

VERDICT: Final = "x-moldy-authz"
REASON: Final = "x-moldy-authz-reason"
KEY: Final = "x-moldy-key"
GATEWAY: Final = "x-moldy-gateway"
UPSTREAM: Final = "x-moldy-upstream"
PATH: Final = "x-moldy-path"
MODEL: Final = "x-moldy-model"
UNAVAILABLE: Final = "authorization_unavailable"

HOSTS: Final = {
    "openai": "api.openai.com",
    "anthropic": "api.anthropic.com",
    "google": "generativelanguage.googleapis.com",
}
TOKEN_HEADERS: Final = {
    "openai": ("authorization", "Bearer "),
    "anthropic": ("x-api-key", ""),
    "google": ("x-goog-api-key", ""),
}
PATHS: Final = {
    "openai": re.compile(r"/openai/v1/(?:responses|chat/completions|embeddings)"),
    "anthropic": re.compile(r"/anthropic/v1/messages"),
    "google": re.compile(
        r"/google/v1(?:beta)?/models/(?P<model>[^/:]+):"
        r"(?:generateContent|streamGenerateContent|embedContent|batchEmbedContents)"
    ),
}


class Refusal(StrEnum):
    """Why a send was refused. The worker reads this from ``x-moldy-authz-reason``."""

    GATEWAY = "gateway_unknown"
    TOKEN_INVALID = "token_invalid"  # noqa: S105 - a reason, not a secret
    TOKEN_USED = "token_used"  # noqa: S105 - a reason, not a secret
    ROUTE = "route_mismatch"
    RUN_ENDED = "run_ended"
    COMPANY = "company_inactive"
    MODEL = "model_not_allowed"
    CREDENTIAL = "credential_unavailable"


class Refused(Exception):
    def __init__(self, reason: Refusal) -> None:
        super().__init__(reason.value)
        self.reason = reason


def official(provider: str, base_url: str | None) -> bool:
    """Only the provider's own address goes through agentgateway.

    An address someone registered is sent directly, where ``app.outbound`` checks the host and
    pins the address it resolved. agentgateway resolves names itself and dials private addresses.
    """
    host = HOSTS.get(provider)
    if host is None:
        return False
    if not base_url:
        return True
    url = urlsplit(base_url)
    return (
        url.scheme == "https"
        and normalize_host(url.hostname or "") == host
        and url.port in (None, 443)
        and not url.username
        and url.path.rstrip("/") in ("", "/v1" if provider == "openai" else "")
    )
