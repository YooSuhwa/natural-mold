"""A new connector implements the same operations regardless of where it keeps tokens."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import pytest

from app.connections import registry
from app.connections.contracts import (
    DelegatedAccount,
    HeaderAccount,
    Owner,
    Profile,
    Unsupported,
)
from tests.connections.fakes import BrokerProvider, DelegatedProvider, VaultProvider


@pytest.fixture(params=[VaultProvider, BrokerProvider, DelegatedProvider])
def adapter(request: pytest.FixtureRequest):
    return request.param()


@pytest.fixture
def owner() -> Owner:
    return Owner("user-reference")


@pytest.fixture
def profile(owner: Owner) -> Profile:
    return Profile(owner, "calendar", "active", "external-reference")


def test_moldy_is_always_available_without_registering_anything() -> None:
    assert registry.get_provider("moldy").kind == "vault"
    with pytest.raises(ValueError, match="always available"):
        registry.unregister("moldy")


def test_registration_cannot_replace_an_existing_adapter(adapter) -> None:
    registry.register(adapter)
    try:
        assert registry.get_provider(adapter.key) is adapter
        with pytest.raises(ValueError, match="duplicate"):
            registry.register(adapter)
    finally:
        registry.unregister(adapter.key)


async def test_start_preserves_the_state_and_scopes(adapter, owner: Owner) -> None:
    start = await adapter.start(
        owner, "calendar", state="unique", scopes=("read",), return_to="https://app.test/done"
    )
    assert start.authorization_url == "https://provider.test/authorize?state=unique"
    assert adapter.scopes == ("read",)


async def test_complete_returns_an_opaque_account(adapter, owner: Owner) -> None:
    result = await adapter.complete(owner, "calendar", state="unique", params={"code": "ok"})
    assert result.external_account_ref == "external-reference"
    assert result.account_hint == "Calendar"
    assert "external-reference" not in repr(result)


async def test_status_follows_the_supplied_account(adapter, profile: Profile) -> None:
    assert await adapter.status(profile) == "active"


async def test_only_the_caller_can_see_resolved_headers(adapter, profile: Profile) -> None:
    result = await adapter.resolve(profile)
    if "headers" in adapter.capabilities:
        assert isinstance(result, HeaderAccount)
        assert result.headers == {"Authorization": "Bearer fixture-value"}
        assert "fixture-value" not in repr(result)
    else:
        assert isinstance(result, DelegatedAccount)
        assert result.account_ref == profile.external_account_ref
        assert "external-reference" not in repr(result)


async def test_revoke_if_available(adapter, profile: Profile) -> None:
    if "revoke" in adapter.capabilities:
        assert await adapter.revoke(profile)
        assert await adapter.status(profile) == "revoked"
    else:
        with pytest.raises(Unsupported):
            await adapter.revoke(profile)


async def test_catalog_is_optional(adapter, profile: Profile) -> None:
    if "catalog" in adapter.capabilities:
        tools = await adapter.list_tools(profile)
        assert tools[0].key == "create"
        assert adapter.policy_tools(profile.definition_key) == tools
        assert not adapter.policy_tools("unknown")
    else:
        with pytest.raises(Unsupported):
            await adapter.list_tools(profile)


async def test_delegated_writes_keep_their_execution_key(adapter, profile: Profile) -> None:
    call_id = str(uuid4())
    if "delegated" in adapter.capabilities:
        result = await adapter.invoke(profile, adapter.tools[0], {}, idempotency_key=call_id)
        assert result.content == {"created": True}
        assert adapter.calls == [call_id]
    else:
        with pytest.raises(Unsupported):
            await adapter.invoke(profile, adapter.tools[0], {}, idempotency_key=call_id)


async def test_account_lookup_never_replays_an_interrupted_write(adapter, profile: Profile) -> None:
    if "execution_lookup" in adapter.capabilities:
        assert await adapter.find_execution(profile, "call") is None
        result = await adapter.invoke(profile, adapter.tools[0], {}, idempotency_key="call")
        assert await adapter.find_execution(profile, "call") == result
        assert adapter.calls == ["call"]
    else:
        with pytest.raises(Unsupported):
            await adapter.find_execution(profile, "call")


def test_webhook_is_optional(adapter) -> None:
    with pytest.raises(Unsupported):
        adapter.verify_webhook({}, b"", now=datetime.now(UTC))


def test_external_registration_needs_user_disclosures(adapter) -> None:
    adapter.docs_url = ""
    with pytest.raises(ValueError, match="disclose"):
        registry.register(adapter)


def test_owner_and_profile_hold_no_email(owner: Owner, profile: Profile) -> None:
    assert "@" not in owner.subject
    assert "external-reference" not in repr(profile)
