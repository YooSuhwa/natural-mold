"""Masking a conversation opens no model key that only the authorization server opens."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.credentials import boundary
from app.credentials.creation import CredentialCreation
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.credential import Credential
from app.models.model import Model
from app.models.tool import AgentToolLink, Tool
from app.services.chat.secrets import collect_conversation_secret_values
from app.services.conversation_history_secrets import collect_strict_history_secrets
from tests.agent_runtime.test_company_llm_credential import (
    _agent,
    _company_key,
    _personal_key,
    _scope,
)
from tests.authz.e07_support import company_model
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    create_test_credential,
    unit_context,
)
from tests.conftest import TEST_USER_ID
from tests.llm_gateway.test_registered_models import add_route

__all__ = ["_scope"]
KEY = "saved-model-key"
type Read = Callable[[AsyncSession, Conversation], Awaitable[set[str]]]


async def _shown(db: AsyncSession, chat: Conversation) -> set[str]:
    return await collect_conversation_secret_values(db, chat, unit_context(TEST_USER_ID))


async def _kept(db: AsyncSession, chat: Conversation) -> set[str]:
    assert chat.agent_id is not None
    return await collect_strict_history_secrets(db, chat.agent_id, chat.id)


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[UUID]:
    ids: list[UUID] = []
    original = boundary.credential_service.decrypt_with_external

    async def spy(source: Credential) -> dict[str, object]:
        ids.append(source.id)
        return await original(source)

    monkeypatch.setattr(boundary.credential_service, "decrypt_with_external", spy)
    return ids


async def _chat(db: AsyncSession, agent: Agent) -> Conversation:
    row = Conversation(
        agent_id=agent.id,
        agent_name_snapshot=agent.name,
        last_activity_at=datetime.now(UTC),
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
    )
    db.add(row)
    await db.commit()
    return row


async def _agent_with_key(db: AsyncSession, place: str) -> Agent:
    if place == "company":
        await _company_key(db, KEY, orgs=(TEST_ORG_ID,))
        return await _agent(db)
    if place == "registered":
        model = await company_model(db, TEST_TENANT_ID)
        await add_route(db, model, KEY, 1)
        agent = await _agent(db)
        agent.model_id = model.id
        await db.commit()
        return agent
    key = await _personal_key(db, KEY)
    agent = await _agent(db, default=key if place == "model" else None)
    if place == "agent":
        agent.llm_credential_id = key.id
    if place == "backup":
        key.definition_key = "anthropic"
        backup = Model(
            provider="anthropic", model_name="b", display_name="B", default_credential_id=key.id
        )
        db.add(backup)
        await db.flush()
        agent.model_fallback_list = [str(backup.id)]
        agent.llm_credential_id = (await _personal_key(db, "another-key")).id
    await db.commit()
    return agent


@pytest.mark.parametrize("transport", ["agentgateway", "direct"])
@pytest.mark.parametrize(
    ("read", "place"),
    [(_shown, place) for place in ("agent", "model", "own", "company", "backup", "registered")]
    + [(_kept, place) for place in ("agent", "model", "own", "company", "backup")],
    ids=lambda value: value if isinstance(value, str) else value.__name__,
)
async def test_an_official_key_is_opened_only_by_the_process_that_sends_it(
    db: AsyncSession,
    opened: list[UUID],
    monkeypatch: pytest.MonkeyPatch,
    transport: str,
    read: Read,
    place: str,
) -> None:
    chat = await _chat(db, await _agent_with_key(db, place))
    monkeypatch.setattr(settings, "llm_gateway_transport", transport)
    opened.clear()
    masked = await read(db, chat)
    if transport == "agentgateway":
        assert (opened, masked) == ([], set())
    else:
        assert opened and KEY in masked


async def _own_server_key(db: AsyncSession) -> Credential:
    address = "https://models.example.com/v1"
    return await create_test_credential(
        db,
        CredentialCreation("openai_compatible", "own", {"api_key": KEY, "base_url": address}),
        unit_context(TEST_USER_ID),
    )


@pytest.mark.parametrize("read", [_shown, _kept], ids=["shown", "kept"])
@pytest.mark.parametrize("expired", [False, True])
async def test_a_key_this_process_sends_is_still_masked_by_its_value(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, read: Read, expired: bool
) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    agent = await _agent(db)
    key = await _own_server_key(db)
    model = await db.get_one(Model, agent.model_id)
    model.provider, model.base_url = "openai_compatible", "https://models.example.com/v1"
    agent.llm_credential_id = key.id
    if expired:
        key.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    await db.commit()
    assert KEY in await read(db, await _chat(db, agent))


async def test_the_expired_key_of_a_registered_address_is_still_masked(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    model = await company_model(db, TEST_TENANT_ID)
    model.base_url = "https://models.example.com/v1"
    routes = [await add_route(db, model, KEY, 1), await add_route(db, model, "second-key", 2)]
    for route in routes:
        route.base_url = model.base_url
        key = await db.get_one(Credential, route.credential_id)
        key.allowed_hosts = ["models.example.com"]
    (await db.get_one(Credential, routes[0].credential_id)).expires_on = datetime.now(
        UTC
    ).date() - timedelta(days=1)
    agent = await _agent(db)
    agent.model_id = model.id
    await db.commit()
    assert {KEY, "second-key"} <= await _shown(db, await _chat(db, agent))


@pytest.mark.parametrize("read", [_shown, _kept], ids=["shown", "kept"])
async def test_an_official_key_a_tool_sends_itself_is_still_masked(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, read: Read
) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    key = await _personal_key(db, KEY)
    agent = await _agent(db)
    agent.llm_credential_id = key.id
    tool = Tool(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        name="images",
        definition_key="http_request",
        credential_id=key.id,
    )
    db.add(tool)
    await db.flush()
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id))
    await db.commit()
    assert KEY in await read(db, await _chat(db, agent))
