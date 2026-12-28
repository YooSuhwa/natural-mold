"""An expired key is passed over while another one works; a key somebody picked is not replaced."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_resolution import (
    resolve_llm_api_key_for_agent,
    resolved_llm_credential_id,
)
from app.agent_runtime.fallback_credentials import bind_fallback_credentials
from app.config import settings
from app.credentials.creation import CredentialCreation
from app.exceptions import AppError
from app.llm_gateway.registry import resolve_chat_key
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.llm_route import LlmRoute
from app.models.model import Model
from tests.agent_runtime.test_company_llm_credential import (
    _access,
    _agent,
    _company_key,
    _personal_key,
    _resolve,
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
from tests.llm_gateway.test_registered_models import actors, add_route

__all__ = ["_scope"]
TODAY = datetime.now(UTC).date()
YESTERDAY = TODAY - timedelta(days=1)


@pytest.fixture(autouse=True, params=["direct", "agentgateway"])
def _transport(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_gateway_transport", request.param)


async def _in_order(db: AsyncSession, *keys: Credential, expired: tuple[int, ...] = ()) -> None:
    """Save ``keys`` as registered one day apart, the last one yesterday."""
    for index, key in enumerate(keys):
        age = timedelta(days=len(keys) - index)
        key.created_at = datetime.now(UTC).replace(tzinfo=None) - age
        key.expires_on = YESTERDAY if index in expired else TODAY
    await db.commit()


async def _expire(db: AsyncSession, *routes: LlmRoute) -> None:
    for route in routes:
        key = await db.get_one(Credential, route.credential_id)
        key.expires_on = YESTERDAY
    await db.commit()


def _entry(model: Model) -> dict[str, str | None]:
    return {
        "provider": model.provider,
        "model_name": model.model_name,
        "model_id": str(model.id),
        "base_url": None,
    }


@pytest.mark.parametrize("expired", [(), (0,), (1,)], ids=["none", "first", "second"])
async def test_a_model_runs_on_the_registered_routes_that_are_left(
    db: AsyncSession, expired: tuple[int, ...]
) -> None:
    agent, access, model = await actors(db)
    routes = [await add_route(db, model, "first", 1), await add_route(db, model, "second", 2)]
    await _expire(db, *(routes[index] for index in expired))
    _, bound = await resolve_chat_key(db, agent, access, resolve_llm_api_key_for_agent)
    left = [route.id for index, route in enumerate(routes) if index not in expired]
    assert [item.row.id for item in bound] == left
    assert resolved_llm_credential_id() == str(bound[0].credential.id)


@pytest.mark.parametrize("expired", [(1,), (0, 1)], ids=["one", "all"])
async def test_an_expired_backup_route_leaves_the_own_model_running(
    db: AsyncSession, expired: tuple[int, ...]
) -> None:
    agent, access, model = await actors(db)
    await add_route(db, model, "main", 1)
    reserve = await company_model(db, TEST_TENANT_ID, "Reserve")
    routes = [await add_route(db, reserve, "kept", 1), await add_route(db, reserve, "old", 2)]
    await _expire(db, *(routes[index] for index in expired))
    key, _ = await resolve_chat_key(db, agent, access, resolve_llm_api_key_for_agent)
    assert key is not None
    backups = await bind_fallback_credentials(
        db, [_entry(reserve)], agent, access, record_credential_ids=True
    )
    left = [str(route.credential_id) for i, route in enumerate(routes) if i not in expired]
    assert [item["resolved_credential_id"] for item in backups or []] == left


@pytest.mark.parametrize("make", [_personal_key, _company_key], ids=["personal", "company"])
@pytest.mark.parametrize("expired", ["newest", "older"])
async def test_the_newest_working_key_is_chosen(
    db: AsyncSession, make: Callable[..., Awaitable[Credential]], expired: str
) -> None:
    reach = {"orgs": (TEST_ORG_ID,)} if make is _company_key else {}
    older, newest = [await make(db, name, **reach) for name in ("sk-older", "sk-newest")]
    await _in_order(db, older, newest, expired=(1,) if expired == "newest" else (0,))
    key = await _resolve(db, await _agent(db))
    used, value = (older, "sk-older") if expired == "newest" else (newest, "sk-newest")
    assert resolved_llm_credential_id() == str(used.id)
    assert key == ("" if settings.llm_gateway_transport == "agentgateway" else value)


async def test_a_company_key_serves_a_member_whose_own_key_expired(db: AsyncSession) -> None:
    own = await _personal_key(db, "sk-own")
    company = await _company_key(db, "sk-company", orgs=(TEST_ORG_ID,))
    await _in_order(db, own, expired=(0,))
    await _resolve(db, await _agent(db))
    assert resolved_llm_credential_id() == str(company.id)


async def test_an_expired_key_of_another_server_does_not_stop_a_model(db: AsyncSession) -> None:
    keys = [
        await create_test_credential(
            db,
            CredentialCreation(
                definition_key="openai_compatible",
                name=name,
                data={"api_key": f"sk-{name}", "base_url": f"https://{name}.example.com/v1"},
            ),
            unit_context(TEST_USER_ID),
        )
        for name in ("ours", "other")
    ]
    await _in_order(db, *keys, expired=(1,))
    model = Model(
        provider="openai_compatible",
        model_name="local-model",
        display_name="Local",
        base_url="https://ours.example.com/v1",
    )
    db.add(model)
    await db.flush()
    db.add(
        Agent(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            name="Local agent",
            system_prompt="hi",
            model_id=model.id,
        )
    )
    await db.commit()
    agent = (await db.scalars(select(Agent).where(Agent.model_id == model.id))).one()
    await db.refresh(agent, attribute_names=["model", "llm_credential"])
    assert await _resolve(db, agent) == "sk-ours"


@pytest.mark.parametrize("kind", ["personal", "company", "routes"])
async def test_the_run_is_refused_as_expired_only_when_no_key_is_left(
    db: AsyncSession, kind: str
) -> None:
    if kind == "routes":
        agent, access, model = await actors(db)
        await _expire(db, await add_route(db, model, "a", 1), await add_route(db, model, "b", 2))
    else:
        if kind == "personal":
            keys = [await _personal_key(db, "sk-a"), await _personal_key(db, "sk-b")]
        else:
            keys = [await _company_key(db, name, orgs=(TEST_ORG_ID,)) for name in ("sk-a", "sk-b")]
        await _in_order(db, *keys, expired=(0, 1))
        agent = await _agent(db)
        access = _access(agent)
    with pytest.raises(AppError) as refused:
        await resolve_chat_key(db, agent, access, resolve_llm_api_key_for_agent)
    assert (refused.value.code, refused.value.status) == ("credential_expired", 403)


@pytest.mark.parametrize("picked", ["agent", "model"])
async def test_a_picked_key_that_expired_is_refused_instead_of_replaced(
    db: AsyncSession, picked: str
) -> None:
    chosen, spare = await _personal_key(db, "sk-chosen"), await _personal_key(db, "sk-spare")
    await _in_order(db, chosen, spare, expired=(0,))
    agent = await _agent(db, default=chosen if picked == "model" else None)
    if picked == "agent":
        agent.llm_credential_id = chosen.id
        await db.commit()
        await db.refresh(agent, attribute_names=["llm_credential"])
    with pytest.raises(AppError) as refused:
        await _resolve(db, agent)
    assert refused.value.code == "credential_expired"


@pytest.mark.parametrize("expired", [(0,), (0, 1)], ids=["one", "all"])
async def test_a_service_call_uses_the_routes_that_are_left(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, expired: tuple[int, ...]
) -> None:
    from app.llm_gateway import registry
    from app.llm_gateway.contracts import CallSpec, Route
    from tests.conftest import TestSession

    agent, _, model = await actors(db)
    routes = [await add_route(db, model, "first", 1), await add_route(db, model, "second", 2)]
    model.default_credential_id = routes[0].credential_id
    await db.commit()
    await _expire(db, *(routes[index] for index in expired))
    monkeypatch.setattr("app.database.async_session", TestSession)
    spec = CallSpec("memory", TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID, agent.id, uuid4())
    asked = Route(
        model.provider,
        model.model_name,
        "",
        model_id=model.id,
        credential_id=routes[0].credential_id,
    )
    if expired == (0, 1):
        with pytest.raises(AppError) as refused:
            await registry.service_route(spec, asked)
        assert refused.value.code == "credential_expired"
        return
    chosen, _ = await registry.service_route(spec, asked)
    assert (chosen.registration_id, chosen.credential_id) == (routes[1].id, routes[1].credential_id)


async def test_what_is_recorded_about_the_choice_names_the_key_in_use(db: AsyncSession) -> None:
    from app.authz.independent_job_capabilities import _llm_credentials
    from app.services.conversation_history_secrets import _provider_credential_id
    from app.services.room_work_consent import _model_candidates

    older, newest = await _personal_key(db, "sk-older"), await _personal_key(db, "sk-newest")
    await _in_order(db, older, newest, expired=(1,))
    agent = await _agent(db)
    access = _access(agent)
    await _resolve(db, agent)
    assert resolved_llm_credential_id() == str(older.id)
    pinned = await _llm_credentials(db, agent, access)
    agreed = await _model_candidates(db, agent, agent.model, access, primary=True, authz=None)
    masked: list[UUID | None] = [await _provider_credential_id(db, agent)]
    assert [row["id"] for row in pinned] == masked == [older.id]
    assert [row["id"] for row in agreed] == [str(older.id)]
