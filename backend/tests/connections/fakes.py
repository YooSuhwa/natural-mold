"""Synthetic connections. No OAuth server, personal data or outbound requests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

from app.connections.contracts import (
    Capability,
    Completed,
    ConnectionProvider,
    DelegatedAccount,
    HeaderAccount,
    Kind,
    Owner,
    Profile,
    ProviderTool,
    Start,
    Status,
    ToolResult,
)


class VaultProvider(ConnectionProvider):
    name = "Calendar"
    kind: Kind = "vault"
    token_storage = "몰디가 보관합니다."
    docs_url = "https://provider.test/privacy"
    definitions: Mapping[str, str] = {"calendar": "Calendar"}
    capabilities: frozenset[Capability] = frozenset({"headers"})

    def __init__(self, key: str = "demo"):
        self.key = key
        self.owners: list[Owner] = []
        self.calls: list[str] = []
        self.scopes: tuple[str, ...] = ()
        self.tools = (
            ProviderTool("create", "Create", "Create a calendar event", {"type": "object"}),
        )
        self.revoked = False

    async def start(
        self,
        owner: Owner,
        definition_key: str,
        *,
        state: str,
        scopes: tuple[str, ...],
        return_to: str,
    ) -> Start:
        self.owners.append(owner)
        self.scopes = scopes
        return Start("https://provider.test/authorize?" + urlencode({"state": state}))

    async def complete(
        self, owner: Owner, definition_key: str, *, state: str, params: dict[str, Any]
    ) -> Completed:
        self.owners.append(owner)
        code = str(params.get("code", ""))
        if code != "ok" and not code.startswith("ok-"):
            raise ValueError("authorization rejected")
        return Completed("external-reference" + code[2:], "Calendar")

    async def status(self, profile: Profile) -> Status:
        return "revoked" if self.revoked else profile.status

    async def resolve(self, profile: Profile) -> HeaderAccount | DelegatedAccount:
        return HeaderAccount({"Authorization": "Bearer fixture-value"})


class BrokerProvider(VaultProvider):
    kind: Kind = "broker"
    capabilities: frozenset[Capability] = frozenset({"headers", "revoke"})
    token_storage = "중개 서버가 보관합니다."

    async def revoke(self, profile: Profile) -> bool:
        self.revoked = True
        return True


class DelegatedProvider(BrokerProvider):
    kind: Kind = "delegated"
    capabilities: frozenset[Capability] = frozenset(
        {"delegated", "revoke", "catalog", "execution_lookup"}
    )
    token_storage = "서비스 공급자가 보관합니다."

    async def resolve(self, profile: Profile) -> DelegatedAccount:
        assert profile.external_account_ref
        return DelegatedAccount(profile.external_account_ref)

    def policy_tools(self, definition_key: str) -> tuple[ProviderTool, ...]:
        return self.tools if definition_key in self.definitions else ()

    async def list_tools(self, profile: Profile) -> tuple[ProviderTool, ...]:
        return self.tools

    async def invoke(
        self,
        profile: Profile,
        tool: ProviderTool,
        arguments: dict[str, Any],
        *,
        idempotency_key: str,
    ) -> ToolResult:
        self.calls.append(idempotency_key)
        return ToolResult({"created": True})

    async def find_execution(self, profile: Profile, idempotency_key: str) -> ToolResult | None:
        return ToolResult({"created": True}) if idempotency_key in self.calls else None
