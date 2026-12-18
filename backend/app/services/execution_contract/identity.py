"""Server-owned origin keys. Neither the payload nor a physical run is the retry key."""

import hashlib
import hmac
import json
from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from app.security.key_provider import get_keys


class ContractError(Exception):
    def __init__(self, code: str, *, retryable: bool = False):
        super().__init__(code)
        self.code = code
        self.retryable = retryable


@dataclass(frozen=True, slots=True)
class Scope:
    tenant_id: UUID
    org_id: UUID | None

    def require_active(self) -> None:
        from app.authz.execution_mode import available

        if not self.org_id or not available(self.tenant_id, self.org_id):
            raise ContractError("unsupported")

    def require_effect(self, kind: str) -> None:
        if kind == "search_probe":
            from app.authz.execution_mode import company_available

            if self.org_id is not None or not company_available(self.tenant_id):
                raise ContractError("unsupported")
            return
        self.require_active()

    def columns(self) -> dict[str, UUID | str | None]:
        return {
            "tenant_id": self.tenant_id,
            "org_id": self.org_id,
            "scope_kind": "org" if self.org_id else "tenant",
            "scope_id": self.org_id or self.tenant_id,
        }


@dataclass(frozen=True, slots=True)
class Origin:
    scope: Scope
    kind: str
    caller: UUID
    target: UUID
    source_id: str
    revision: int = 1
    origin_request_id: UUID | None = None

    def key(self) -> str:
        if self.revision < 1 or not self.source_id or not self.kind:
            raise ContractError("unsupported")
        return digest(
            [
                str(self.scope.tenant_id),
                str(self.scope.org_id),
                self.kind,
                str(self.caller),
                str(self.target),
                self.source_id,
                self.revision,
            ]
        )


def classify(
    event: Literal[
        "approval",
        "connection",
        "dequeue",
        "delegate",
        "edit",
        "send",
        "regenerate",
        "fork",
        "independent",
        "retry",
        "steer",
    ],
) -> str:
    match event:
        case "approval" | "connection" | "dequeue" | "steer":
            return "continue"
        case "delegate":
            return "child_path"
        case "independent":
            return "linked_request"
        case "send" | "edit" | "regenerate" | "fork" | "retry":
            return "new"
        case _:
            raise ContractError("unsupported")


def _encoded(value: object) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")
    ).encode()


def digest(value: object) -> str:
    return hashlib.sha256(_encoded(value)).hexdigest()


def fingerprints(value: object) -> dict[str, str]:
    data = b"moldy/execution/v1\0" + _encoded(value)
    return {key.key_id: hmac.new(key.raw, data, "sha256").hexdigest() for key in get_keys()}


def verify_input(version: str, expected: str, candidates: dict[str, str]) -> None:
    if not hmac.compare_digest(candidates.get(version, ""), expected):
        raise ContractError("request_conflict")
