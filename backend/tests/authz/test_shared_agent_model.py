"""Which model an editor may choose for an agent someone else owns."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import joinedload

from app.agent_runtime.assistant.tools.write_tools import build_write_tools
from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    LLMCredentialRequiredError,
    resolve_llm_api_key_for_agent,
)
from app.agent_runtime.identity import (
    AGENT_IDENTITY_FIXED,
    AGENT_IDENTITY_PER_USER,
    AgentRunSource,
    resolve_agent_run_identity,
)
from app.authz.company_catalog import POLICY_KEY
from app.config import settings
from app.credentials import tenant_encryption
from app.credentials.service import PROVIDER_TO_DEFINITION_KEY
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.credential import Credential
from app.models.model import Model
from app.models.organization import Organization
from app.services.chat.secrets import collect_conversation_secret_values
from tests.authz.d04_support import OTHER_USER_ID, seed_scope
from tests.authz.e01_support import add_credential
from tests.authz.shared_agent_support import (
    EDITOR,
    Access,
    SharedAgent,
    access,
    linked_agent,
    screen_request,
)
from tests.authz.unit_scope_fixture import TEST_ORG_ID, unit_context
from tests.conftest import TEST_USER_ID, TestSession

FACTORY = "app.agent_runtime.assistant.tools.write_tools.async_session_factory"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, legacy_skill_policy: bool) -> None:
    await seed_scope(db)


@pytest.fixture
def use(test_app: FastAPI, monkeypatch: pytest.MonkeyPatch) -> Access:
    return access(test_app, monkeypatch)


@pytest.fixture
async def shared(db: AsyncSession) -> SharedAgent:
    """Another member's agent on an OpenAI model with a key the owner connected."""
    found = await linked_agent(db, owner=OTHER_USER_ID, links=OTHER_USER_ID)
    credential = await add_credential(db, owner=OTHER_USER_ID, definition_key="openai")
    found.agent.llm_credential_id = credential.id
    await db.commit()
    return found


async def _model(db: AsyncSession, provider: str = "openai", **values: object) -> Model:
    name = f"m-{uuid4().hex[:6]}"
    model = Model(provider=provider, model_name=name, display_name=name, **values)
    db.add(model)
    await db.commit()
    return model


def _may_use(*models: Model) -> tuple[tuple[str, str], ...]:
    return tuple(("can_use", f"llm_model:{model.id}") for model in models)


async def _choice(agent_id: UUID) -> tuple[UUID | None, list[str] | None, str]:
    async with TestSession() as db:
        row = await db.get_one(Agent, agent_id)
        return row.model_id, row.model_fallback_list, row.name


async def _screen(client: AsyncClient, agent: Agent, **changes: object) -> dict[str, object]:
    body = await client.get(f"/api/agents/{agent.id}")
    assert body.status_code == 200, body.text
    return screen_request(body.json(), **changes)


async def test_an_editor_chooses_another_model_the_owners_key_already_goes_to(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    other, spare = await _model(db), await _model(db, "anthropic")
    use(shared.agent, *EDITOR, also=_may_use(other, spare))
    request = await _screen(
        client, shared.agent, model_id=str(other.id), model_fallback_ids=[str(spare.id)]
    )
    saved = await client.put(f"/api/agents/{shared.agent.id}", json=request)
    assert saved.status_code == 200, saved.text
    assert (await _choice(shared.agent.id))[:2] == (other.id, [str(spare.id)])


@pytest.mark.parametrize(
    ("provider", "base_url"),
    [
        ("anthropic", None),
        ("openai", "https://gateway.example.com/v1"),
        ("openai_compatible", "https://gateway.example.com/v1"),
    ],
)
async def test_the_owners_key_never_goes_somewhere_new(
    client: AsyncClient,
    db: AsyncSession,
    use: Access,
    shared: SharedAgent,
    provider: str,
    base_url: str | None,
) -> None:
    elsewhere = await _model(db, provider, base_url=base_url)
    use(shared.agent, *EDITOR, also=_may_use(elsewhere))
    before = await _choice(shared.agent.id)
    request = await _screen(client, shared.agent, name="New", model_id=str(elsewhere.id))
    refused = await client.put(f"/api/agents/{shared.agent.id}", json=request)
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["code"] == "owner_only_settings"
    assert refused.json()["error"]["details"] == {"settings": ["model_connection"]}
    with patch(FACTORY, TestSession):
        answer = await _assistant(shared.agent).ainvoke({"model_name": elsewhere.display_name})
    assert "소유자만 바꿀 수 있는 설정" in answer
    assert await _choice(shared.agent.id) == before


@pytest.mark.parametrize("why", ["provider", "address", "default key"])
async def test_without_a_connected_key_another_of_the_owners_keys_is_not_brought_in(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent, why: str
) -> None:
    shared.agent.llm_credential_id = None
    values: dict[str, object] = {}
    if why == "address":
        values["base_url"] = "https://gateway.example.com/v1"
    if why == "default key":
        own = await add_credential(db, owner=OTHER_USER_ID, definition_key="openai")
        values["default_credential_id"] = own.id
    other = await _model(db, "anthropic" if why == "provider" else "openai", **values)
    use(shared.agent, *EDITOR, also=_may_use(other))
    before = await _choice(shared.agent.id)
    refused = await client.put(
        f"/api/agents/{shared.agent.id}", json={"name": "New", "model_id": str(other.id)}
    )
    assert refused.status_code == 403, refused.text
    assert refused.json()["error"]["details"] == {"settings": ["model_connection"]}
    with patch(FACTORY, TestSession):
        answer = await _assistant(shared.agent).ainvoke({"model_name": other.display_name})
    assert "소유자만 바꿀 수 있는 설정" in answer
    assert await _choice(shared.agent.id) == before


async def test_without_a_connected_key_a_model_on_the_same_route_will_do(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    shared.agent.llm_credential_id = None
    other = await _model(db)
    use(shared.agent, *EDITOR, also=_may_use(other))
    saved = await client.put(f"/api/agents/{shared.agent.id}", json={"model_id": str(other.id)})
    assert saved.status_code == 200, saved.text
    assert (await _choice(shared.agent.id))[0] == other.id


@pytest.mark.parametrize("why", ["disabled", "another address"])
async def test_a_connected_key_that_is_not_used_does_not_bring_in_another(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent, why: str
) -> None:
    connected = await db.get_one(Credential, shared.agent.llm_credential_id)
    provider, base_url = "openai", None
    if why == "disabled":
        await tenant_encryption.seal(connected, {"api_key": "connected"}, db=db)
        connected.status = "disabled"
    else:
        provider, base_url = "openai_compatible", "https://gateway.example.com/v1"
        connected.definition_key = provider
        moved = {"api_key": "connected", "base_url": "https://old.example.com/v1"}
        await tenant_encryption.seal(connected, moved, db=db)
    keys = [await add_credential(db, owner=OTHER_USER_ID, definition_key=provider) for _ in "ab"]
    current, other = [
        await _model(db, provider, base_url=base_url, default_credential_id=key.id) for key in keys
    ]
    shared.agent.model_id = current.id
    use(shared.agent, *EDITOR, also=_may_use(other))
    await db.commit()
    url = f"/api/agents/{shared.agent.id}"
    refused = await client.put(url, json={"model_id": str(other.id)})
    assert refused.status_code == 403, refused.text
    connected.status = "active"
    await tenant_encryption.seal(connected, {"api_key": "connected", "base_url": base_url}, db=db)
    await db.commit()
    assert (await client.put(url, json={"model_id": str(other.id)})).status_code == 200


@pytest.mark.parametrize("whose", ["owner", "connected", "current", "someone"])
async def test_a_fallback_model_does_not_bring_in_another_of_the_owners_keys(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent, whose: str
) -> None:
    key = shared.agent.llm_credential_id
    if whose != "connected":
        holder = TEST_USER_ID if whose == "someone" else OTHER_USER_ID
        key = (await add_credential(db, owner=holder, definition_key="anthropic")).id
    if whose == "current":
        shared.agent.llm_credential_id = None
        (await db.get_one(Model, shared.agent.model_id)).default_credential_id = key
    spare = await _model(db, "anthropic", default_credential_id=key)
    use(shared.agent, *EDITOR, also=_may_use(spare))
    reply = await client.put(
        f"/api/agents/{shared.agent.id}", json={"model_fallback_ids": [str(spare.id)]}
    )
    assert reply.status_code == (403 if whose == "owner" else 200), reply.text


@pytest.mark.parametrize("why", ["hidden", "not-allowed", "turned-off"])
@pytest.mark.parametrize("field", ["model", "fallback", "assistant"])
async def test_an_editor_chooses_only_from_their_model_list(
    client: AsyncClient,
    db: AsyncSession,
    use: Access,
    shared: SharedAgent,
    why: str,
    field: str,
) -> None:
    model = await _model(db, is_visible=why != "hidden")
    if why == "turned-off":
        organization = await db.get_one(Organization, TEST_ORG_ID)
        organization.settings = {
            POLICY_KEY: {"items": [{"type": "model", "id": str(model.id), "enabled": False}]}
        }
        await db.commit()
    use(shared.agent, *EDITOR, also=() if why == "not-allowed" else _may_use(model))
    before = await _choice(shared.agent.id)
    if field == "assistant":
        with patch(FACTORY, TestSession):
            answer = await _assistant(shared.agent).ainvoke({"model_name": model.display_name})
        assert "찾을 수 없습니다" in answer
    else:
        change: dict[str, object] = (
            {"model_id": str(model.id)}
            if field == "model"
            else {"model_fallback_ids": [str(model.id)]}
        )
        refused = await client.put(f"/api/agents/{shared.agent.id}", json={"name": "New", **change})
        assert refused.status_code == 404, refused.text
        assert refused.json()["error"]["code"] == "MODEL_NOT_FOUND"
    assert await _choice(shared.agent.id) == before


async def test_models_left_as_they_are_are_not_asked_about(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    current = await db.get_one(Model, shared.agent.model_id)
    spare = await _model(db, is_visible=False)
    current.is_visible = False
    shared.agent.model_fallback_list = [str(spare.id)]
    use(shared.agent, *EDITOR)
    await db.commit()
    request = await _screen(client, shared.agent, name="New")
    saved = await client.put(f"/api/agents/{shared.agent.id}", json=request)
    assert saved.status_code == 200, saved.text
    assert await _choice(shared.agent.id) == (current.id, [str(spare.id)], "New")


@pytest.mark.parametrize("connected", ["in use", "expired", "disabled", "none"])
async def test_an_editor_is_told_beforehand_exactly_what_a_save_refuses(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent, connected: str
) -> None:
    current = await db.get_one(Model, shared.agent.model_id)
    if connected == "none":
        shared.agent.llm_credential_id = None
    else:
        key = await db.get_one(Credential, shared.agent.llm_credential_id)
        await tenant_encryption.seal(key, {"api_key": "connected"}, db=db)
        key.status = "disabled" if connected == "disabled" else "active"
        if connected == "expired":
            key.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    owners, someones = [
        (await add_credential(db, owner=owner, definition_key="openai")).id
        for owner in (OTHER_USER_ID, TEST_USER_ID)
    ]
    offered = [
        current,
        await _model(db),
        await _model(db, "anthropic"),
        await _model(db, base_url="https://gateway.example.com/v1"),
        await _model(db, default_credential_id=owners),
        await _model(db, "anthropic", default_credential_id=owners),
        await _model(db, default_credential_id=someones),
        await _model(db, "anthropic", default_credential_id=shared.agent.llm_credential_id),
    ]
    unlisted = await _model(db, "anthropic", default_credential_id=owners)
    use(shared.agent, *EDITOR, also=_may_use(*offered))
    url = f"/api/agents/{shared.agent.id}"
    told = await client.get(f"{url}/owner-only-models")
    assert told.status_code == 200, told.text

    async def refused(change: dict[str, object], undo: dict[str, object]) -> bool:
        reply = await client.put(url, json=change)
        if reply.status_code == 200:
            assert (await client.put(url, json=undo)).status_code == 200
            return False
        assert reply.json()["error"]["details"] == {"settings": ["model_connection"]}
        return True

    ids = [str(model.id) for model in offered]
    assert str(unlisted.id) not in told.text
    assert (ids[4] in told.json()["model_ids"]) == (connected in {"disabled", "none"})
    assert set(told.json()["model_ids"]) == {
        i for i in ids if await refused({"model_id": i}, {"model_id": str(current.id)})
    }
    assert set(told.json()["fallback_ids"]) == {
        i for i in ids if await refused({"model_fallback_ids": [i]}, {"model_fallback_ids": []})
    }


async def test_models_the_agent_has_are_not_among_what_a_save_refuses(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    shared.agent.llm_credential_id = None
    owners = await add_credential(db, owner=OTHER_USER_ID, definition_key="anthropic")
    spare = await _model(db, "anthropic", default_credential_id=owners.id)
    shared.agent.model_fallback_list = [str(spare.id)]
    use(shared.agent, *EDITOR, also=_may_use(spare))
    await db.commit()
    told = await client.get(f"/api/agents/{shared.agent.id}/owner-only-models")
    assert told.json() == {"model_ids": [str(spare.id)], "fallback_ids": []}


async def test_only_who_may_edit_asks_what_a_save_refuses(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    use(shared.agent, "can_run", "can_view_config")
    refused = await client.get(f"/api/agents/{shared.agent.id}/owner-only-models")
    assert refused.status_code == 403, refused.text


async def test_a_deleted_fallback_model_leaves_the_settings(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    hidden = await _model(db, is_visible=False)
    shared.agent.model_fallback_list = [str(uuid4()), str(hidden.id)]
    use(shared.agent, *EDITOR)
    await db.commit()
    shown = await client.get(f"/api/agents/{shared.agent.id}")
    assert shown.json()["model_fallback_ids"] == [str(hidden.id)]
    saved = await client.put(
        f"/api/agents/{shared.agent.id}", json=screen_request(shown.json(), name="New")
    )
    assert saved.status_code == 200, saved.text
    assert (await _choice(shared.agent.id))[1:] == ([str(hidden.id)], "New")


@pytest.fixture
async def mine(db: AsyncSession, use: Access) -> SharedAgent:
    """My agent on an OpenAI model with my key connected."""
    found = await linked_agent(db, owner=TEST_USER_ID, links=TEST_USER_ID)
    found.agent.llm_credential_id = (await add_credential(db, definition_key="openai")).id
    use(found.agent, *EDITOR)
    await db.commit()
    return found


@pytest.mark.parametrize(
    ("provider", "base_url"),
    [("anthropic", None), ("custom", None), ("openai", "https://gateway.example.com/v1")],
)
async def test_the_owner_picks_the_key_again_when_the_model_goes_elsewhere(
    client: AsyncClient,
    db: AsyncSession,
    use: Access,
    mine: SharedAgent,
    provider: str,
    base_url: str | None,
) -> None:
    other = await _model(db, provider, base_url=base_url)
    use(mine.agent, *EDITOR, also=_may_use(other))
    before = await _choice(mine.agent.id)
    url = f"/api/agents/{mine.agent.id}"
    refused = await client.put(url, json={"name": "New", "model_id": str(other.id)})
    assert refused.status_code == 422, refused.text
    assert refused.json()["error"]["code"] == "model_key_mismatch"
    with patch(FACTORY, TestSession):
        answer = await _assistant(mine.agent).ainvoke({"model_name": other.display_name})
    assert "키" in answer and "바꾸지 않았습니다" in answer
    assert await _choice(mine.agent.id) == before
    both = {"model_id": str(other.id), "llm_credential_id": None}
    saved = await client.put(url, json=both)
    assert saved.status_code == 200, saved.text
    assert (await _choice(mine.agent.id))[0] == other.id


async def test_the_owner_changes_only_the_model_where_the_key_already_goes(
    client: AsyncClient, db: AsyncSession, mine: SharedAgent
) -> None:
    other = await _model(db)
    url = f"/api/agents/{mine.agent.id}"
    saved = await client.put(url, json={"model_id": str(other.id)})
    assert saved.status_code == 200, saved.text
    assert (await _choice(mine.agent.id))[0] == other.id


async def test_an_agent_saved_with_the_wrong_key_can_still_be_edited(
    client: AsyncClient, db: AsyncSession, mine: SharedAgent
) -> None:
    current = await _model(db, "anthropic")
    mine.agent.model_id = current.id
    await db.commit()
    url = f"/api/agents/{mine.agent.id}"
    saved = await client.put(url, json={"name": "New", "model_id": str(current.id)})
    assert saved.status_code == 200, saved.text
    again = await client.put(url, json={"model_id": str((await _model(db, "anthropic")).id)})
    assert again.json()["error"]["code"] == "model_key_mismatch"


async def _run_key(agent_id: UUID) -> str | None:
    """Chat, API, schedule, workflow and helper runs all ask this for the model's key."""
    async with TestSession() as session:
        agent = await session.get_one(
            Agent,
            agent_id,
            options=[joinedload(Agent.model), joinedload(Agent.llm_credential)],
        )
        run = resolve_agent_run_identity(
            agent_id=agent.id,
            agent_owner_user_id=agent.user_id,
            runtime_name=agent.runtime_name,
            identity_mode=agent.identity_mode,
            source=AgentRunSource.CHAT,
            caller_user_id=TEST_USER_ID,
        )
        access = AgentCredentialAccess(unit_context(TEST_USER_ID), run)
        return await resolve_llm_api_key_for_agent(session, agent, access)


async def test_a_key_that_was_never_sent_there_is_passed_over(
    db: AsyncSession, mine: SharedAgent
) -> None:
    """Agents saved like this kept running on the owner's own key for the provider."""
    connected = await db.get_one(Credential, mine.agent.llm_credential_id)
    connected.definition_key = "openai_compatible"
    gateway = {"api_key": "gateway", "base_url": "https://gateway.example.com/v1"}
    await tenant_encryption.seal(connected, gateway, db=db)
    own = await add_credential(db, definition_key="openai")
    await tenant_encryption.seal(own, {"api_key": "own"}, db=db)
    await db.commit()
    assert await _run_key(mine.agent.id) == "own"


@pytest.mark.parametrize("fits", [True, False])
async def test_an_agent_with_the_wrong_key_is_not_ready(
    client: AsyncClient, db: AsyncSession, use: Access, mine: SharedAgent, fits: bool
) -> None:
    model = await _model(db, "openai" if fits else "anthropic")
    mine.agent.model_id = model.id
    await db.commit()
    use(mine.agent, *EDITOR, also=_may_use(model))
    body = (await client.get(f"/api/agents/{mine.agent.id}/readiness")).json()
    found = next(item for item in body["items"] if item["kind"] == "llm_model")
    assert found["result"] == ("ready" if fits else "connect_by_me")
    if not fits:
        assert found["credential"] == {"mode": "shared", "status": "unusable"}
        assert found["action"] == {"type": "choose_model_key"}
        assert body["overall"] != "ready"


@pytest.mark.parametrize("seen_by", [EDITOR, ("can_run",)], ids=["editor", "runner"])
@pytest.mark.parametrize("identity", [AGENT_IDENTITY_PER_USER, AGENT_IDENTITY_FIXED])
async def test_readiness_goes_by_the_key_the_run_would_use(
    client: AsyncClient, db: AsyncSession, use: Access, identity: str, seen_by: tuple[str, ...]
) -> None:
    """The owner's key is for another provider; a caller with their own key does not need it."""
    found = await linked_agent(db, owner=OTHER_USER_ID, links=OTHER_USER_ID)
    model = await _model(db, "anthropic")
    owners = await add_credential(db, definition_key="openai", owner=OTHER_USER_ID)
    own = await add_credential(db, definition_key="anthropic")
    await tenant_encryption.seal(own, {"api_key": "own"}, db=db)
    found.agent.model_id, found.agent.llm_credential_id = model.id, owners.id
    found.agent.identity_mode = identity
    await db.commit()
    use(found.agent, *seen_by, also=_may_use(model), owner=_may_use(model))
    body = (await client.get(f"/api/agents/{found.agent.id}/readiness")).json()
    item = next(item for item in body["items"] if item["kind"] == "llm_model")
    if identity == AGENT_IDENTITY_PER_USER:
        assert await _run_key(found.agent.id) == "own"
        assert item["result"] == "ready"
        return
    with pytest.raises(LLMCredentialRequiredError):
        await _run_key(found.agent.id)
    assert item["result"] == "owner_must_connect"
    assert item["action"] == {"type": "choose_model_key"}
    assert ("credential" in item) is (seen_by == EDITOR)
    with patch("app.routers.agent_readiness.owner_needed_count", return_value=0) as notify:
        await client.post(f"/api/agents/{found.agent.id}/readiness/notify-owner")
    notify.assert_awaited_once_with(set())


async def test_a_model_that_needs_no_key_is_ready_whatever_is_connected(
    client: AsyncClient,
    db: AsyncSession,
    use: Access,
    mine: SharedAgent,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    model = await _model(db, "e2e_scripted")
    mine.agent.model_id = model.id
    await db.commit()
    use(mine.agent, *EDITOR, also=_may_use(model))
    body = (await client.get(f"/api/agents/{mine.agent.id}/readiness")).json()
    assert await _run_key(mine.agent.id) is None
    assert next(i["result"] for i in body["items"] if i["kind"] == "llm_model") == "ready"


@pytest.mark.parametrize("case", ["wrong-provider", "expired", "deferred"])
async def test_the_wrong_key_is_still_masked_in_what_is_read(
    db: AsyncSession, mine: SharedAgent, monkeypatch: pytest.MonkeyPatch, case: str
) -> None:
    connected = await db.get_one(Credential, mine.agent.llm_credential_id)
    await tenant_encryption.seal(connected, {"api_key": "a-connected-key"}, db=db)
    if case == "wrong-provider":
        mine.agent.model_id = (await _model(db, "anthropic")).id
    elif case == "expired":
        connected.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    else:
        monkeypatch.setattr(settings, "llm_gateway_transport", "agentgateway")
    context = unit_context(TEST_USER_ID)
    talk = Conversation(
        agent_id=mine.agent.id,
        agent_name_snapshot=mine.agent.name,
        last_activity_at=mine.agent.updated_at,
        user_id=TEST_USER_ID,
        org_id=context.org_id,
        tenant_id=context.tenant_id,
    )
    db.add(talk)
    await db.commit()
    async with TestSession() as session:
        found = await session.get_one(Conversation, talk.id)
        masked = await collect_conversation_secret_values(session, found, context=context)
    assert "a-connected-key" in masked


@pytest.mark.parametrize("provider", ["anthropic", "google", "openrouter", "openai_compatible"])
async def test_a_run_does_not_send_a_key_to_another_provider(
    db: AsyncSession, mine: SharedAgent, provider: str
) -> None:
    bound = await db.get_one(Credential, mine.agent.llm_credential_id)
    await tenant_encryption.seal(bound, {"api_key": "mine"}, db=db)
    await db.commit()
    assert await _run_key(mine.agent.id) == "mine"
    base_url = "https://gateway.example.com/v1" if provider == "openai_compatible" else None
    mine.agent.model_id = (await _model(db, provider, base_url=base_url)).id
    other = await add_credential(db, definition_key=PROVIDER_TO_DEFINITION_KEY[provider])
    await tenant_encryption.seal(other, {"api_key": "other", "base_url": base_url}, db=db)
    await db.commit()
    with pytest.raises(LLMCredentialRequiredError) as stopped:
        await _run_key(mine.agent.id)
    assert "다른 제공자" in stopped.value.message and mine.agent.name in stopped.value.message


def _assistant(agent: Agent):
    tools = build_write_tools(None, agent.id, unit_context(TEST_USER_ID))  # type: ignore[arg-type]
    return next(tool for tool in tools if tool.name == "update_model_config")


async def test_nothing_is_refused_to_the_owner_beforehand(
    client: AsyncClient, db: AsyncSession, mine: SharedAgent
) -> None:
    await _model(db, "anthropic")
    told = await client.get(f"/api/agents/{mine.agent.id}/owner-only-models")
    assert told.json() == {"model_ids": [], "fallback_ids": []}
