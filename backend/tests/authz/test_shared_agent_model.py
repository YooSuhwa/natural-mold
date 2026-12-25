"""Which model an editor may choose for an agent someone else owns."""

from __future__ import annotations

from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.assistant.tools.write_tools import build_write_tools
from app.authz.company_catalog import POLICY_KEY
from app.models.agent import Agent
from app.models.model import Model
from app.models.organization import Organization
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


async def test_without_a_connected_key_any_listed_provider_will_do(
    client: AsyncClient, db: AsyncSession, use: Access, shared: SharedAgent
) -> None:
    shared.agent.llm_credential_id = None
    other = await _model(db, "anthropic")
    use(shared.agent, *EDITOR, also=_may_use(other))
    body = (await client.get(f"/api/agents/{shared.agent.id}")).json()
    assert body["owner_model_connected"] is False
    saved = await client.put(f"/api/agents/{shared.agent.id}", json={"model_id": str(other.id)})
    assert saved.status_code == 200, saved.text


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


async def test_the_owner_still_chooses_any_provider(
    client: AsyncClient, db: AsyncSession, use: Access
) -> None:
    found = await linked_agent(db, owner=TEST_USER_ID, links=TEST_USER_ID)
    credential = await add_credential(db, definition_key="openai")
    found.agent.llm_credential_id = credential.id
    other = await _model(db, "anthropic")
    use(found.agent, *EDITOR)
    body = (await client.get(f"/api/agents/{found.agent.id}")).json()
    assert body["owner_model_connected"] is False
    saved = await client.put(f"/api/agents/{found.agent.id}", json={"model_id": str(other.id)})
    assert saved.status_code == 200, saved.text
    assert (await _choice(found.agent.id))[0] == other.id


async def test_the_screen_is_told_the_owner_connected_a_key(
    client: AsyncClient, use: Access, shared: SharedAgent
) -> None:
    use(shared.agent, *EDITOR)
    body = (await client.get(f"/api/agents/{shared.agent.id}")).json()
    assert body["owner_model_connected"] is True
    assert body["llm_credential_id"] is None


def _assistant(agent: Agent):
    tools = build_write_tools(None, agent.id, unit_context(TEST_USER_ID))  # type: ignore[arg-type]
    return next(tool for tool in tools if tool.name == "update_model_config")
