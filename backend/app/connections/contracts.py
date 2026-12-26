"""The information a connector needs to authorize an account and call its tools."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol
from uuid import UUID

from app.schemas.credential import CredentialFieldSchema

type Capability = Literal[
    "headers", "delegated", "catalog", "webhook", "revoke", "execution_lookup"
]
type Status = Literal["pending", "active", "auth_needed", "revoked"]
type Kind = Literal["vault", "broker", "delegated"]


class Unsupported(Exception):
    """The adapter has no implementation of this optional capability."""


class UnknownExecution(Exception):
    """A write may have taken effect. A later lookup may recover its receipt."""


@dataclass(frozen=True, slots=True)
class Owner:
    subject: str


@dataclass(frozen=True, slots=True)
class Profile:
    owner: Owner
    definition_key: str
    status: Status
    external_account_ref: str | None = field(default=None, repr=False)


@dataclass(frozen=True, slots=True)
class Start:
    authorization_url: str | None = field(default=None, repr=False)
    fields: tuple[CredentialFieldSchema, ...] = field(default=(), repr=False)


@dataclass(frozen=True, slots=True)
class Completed:
    external_account_ref: str | None = field(default=None, repr=False)
    account_hint: str | None = None
    credential_id: UUID | None = None


@dataclass(frozen=True, slots=True)
class HeaderAccount:
    headers: Mapping[str, str] = field(repr=False)


@dataclass(frozen=True, slots=True)
class DelegatedAccount:
    account_ref: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class ProviderTool:
    key: str
    name: str
    description: str
    input_schema: dict[str, Any]
    read_only: bool = False


@dataclass(frozen=True, slots=True)
class ToolResult:
    content: Any = field(repr=False)
    is_error: bool = False


@dataclass(frozen=True, slots=True)
class Event:
    event_id: str
    external_account_ref: str = field(repr=False)
    status: Status


class ConnectionProvider(Protocol):
    key: str
    name: str
    kind: Kind
    token_storage: str
    docs_url: str
    definitions: Mapping[str, str]
    capabilities: frozenset[Capability]

    async def start(
        self,
        owner: Owner,
        definition_key: str,
        *,
        state: str,
        scopes: tuple[str, ...],
        return_to: str,
    ) -> Start: ...

    async def complete(
        self, owner: Owner, definition_key: str, *, state: str, params: dict[str, Any]
    ) -> Completed: ...

    async def status(self, profile: Profile) -> Status: ...

    async def resolve(self, profile: Profile) -> HeaderAccount | DelegatedAccount: ...

    async def revoke(self, profile: Profile) -> bool:
        raise Unsupported("revoke")

    def policy_tools(self, definition_key: str) -> Sequence[ProviderTool]:
        """Public definitions for company policy, without any member's account."""
        return ()

    async def list_tools(self, profile: Profile) -> Sequence[ProviderTool]:
        raise Unsupported("catalog")

    async def invoke(
        self,
        profile: Profile,
        tool: ProviderTool,
        arguments: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> ToolResult:
        raise Unsupported("delegated")

    async def find_execution(self, profile: Profile, idempotency_key: str) -> ToolResult | None:
        raise Unsupported("execution_lookup")

    def verify_webhook(self, headers: Mapping[str, str], body: bytes, *, now: datetime) -> Event:
        raise Unsupported("webhook")
