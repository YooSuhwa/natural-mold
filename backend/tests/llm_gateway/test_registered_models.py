from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    LLMCredentialRequiredError,
    resolve_llm_api_key_for_agent,
)
from app.agent_runtime.fallback_credentials import bind_fallback_credentials
from app.agent_runtime.identity import (
    AgentRunSource,
    make_agent_runtime_name,
    resolve_agent_run_identity,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, with_designation
from app.authz.org_context import OrgContext
from app.llm_gateway.registry import apply_bindings, resolve_chat_key
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.llm_route import LlmRoute
from app.models.model import Model
from app.models.organization import Tenant
from tests.authz.d04_support import OTHER_ORG_ID, seed_scope
from tests.authz.e07_support import company_model, credential
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID


async def add_route(
    db: AsyncSession,
    model: Model,
    key: str,
    priority: int,
    *,
    enabled: bool = True,
    granted: bool = True,
) -> LlmRoute:
    credential_row = await credential(db, tenant_id=TEST_TENANT_ID, key=key)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant
    tenant.settings = with_designation(
        tenant.settings,
        CREDENTIAL_ORGS_KEY,
        credential_row.id,
        [TEST_ORG_ID] if granted else [OTHER_ORG_ID],
    )
    row = LlmRoute(
        tenant_id=TEST_TENANT_ID,
        model_id=model.id,
        provider=model.provider,
        model_name=model.model_name,
        priority=priority,
        credential_id=credential_row.id,
        enabled=enabled,
    )
    db.add(row)
    await db.commit()
    return row


async def actors(db: AsyncSession) -> tuple[Agent, AgentCredentialAccess, Model]:
    await seed_scope(db)
    model = await company_model(db, TEST_TENANT_ID)
    agent_id = uuid4()
    agent = Agent(
        id=agent_id,
        model=model,
        model_id=model.id,
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        name="Mock",
    )
    access = AgentCredentialAccess(
        OrgContext(TEST_ORG_ID, TEST_TENANT_ID, TEST_USER_ID),
        resolve_agent_run_identity(
            agent_id=agent_id,
            agent_owner_user_id=TEST_USER_ID,
            runtime_name=make_agent_runtime_name(agent_id),
            identity_mode="fixed",
            source=AgentRunSource.CHAT,
            caller_user_id=TEST_USER_ID,
        ),
    )
    return agent, access, model


async def test_company_candidates_expand_before_backup_and_pin_each_key(db: AsyncSession) -> None:
    agent, access, model = await actors(db)
    second = await add_route(db, model, "second", 7)
    first = await add_route(db, model, "first", 3)
    await add_route(db, model, "off", 1, enabled=False)
    await add_route(db, model, "other", 2, granted=False)
    other = await company_model(db, TEST_TENANT_ID, "Reserve")
    backup = await add_route(db, other, "backup", 1)
    next_model = {
        "provider": other.provider,
        "model_name": other.model_name,
        "model_id": str(other.id),
        "base_url": None,
    }
    key, bindings = await resolve_chat_key(db, agent, access, resolve_llm_api_key_for_agent)
    fallback = await bind_fallback_credentials(
        db, [next_model], agent, access, record_credential_ids=True
    )
    cfg = AgentConfig(
        org_context=access.context,
        provider=model.provider,
        model_name=model.model_name,
        model_id=str(model.id),
        api_key=key,
        base_url=model.base_url,
        system_prompt="",
        tools_config=[],
        thread_id="mock",
        model_fallback_chain=fallback,
    )
    apply_bindings(cfg, bindings)
    assert cfg.api_key == "first" and cfg.resolved_model_credential_id == str(first.credential_id)
    assert cfg.provider_api_keys == {"openai": "first"}
    assert cfg.llm_credential_scope == "tenant"
    assert cfg.model_fallback_chain
    actual = [
        (entry["api_key"], entry["resolved_credential_id"]) for entry in cfg.model_fallback_chain
    ]
    assert actual == [("second", str(second.credential_id)), ("backup", str(backup.credential_id))]


async def test_disabled_and_unassigned_routes_cannot_silently_use_default(db: AsyncSession) -> None:
    agent, access, model = await actors(db)
    row = await add_route(db, model, "off", 1, enabled=False)
    model.default_credential_id = row.credential_id
    await add_route(db, model, "other", 2, granted=False)
    with pytest.raises(LLMCredentialRequiredError):
        await resolve_chat_key(db, agent, access, resolve_llm_api_key_for_agent)


async def test_unregistered_model_still_uses_its_designated_default(db: AsyncSession) -> None:
    agent, access, model = await actors(db)
    row = await add_route(db, model, "default", 1)
    model.default_credential_id = row.credential_id
    await db.delete(row)
    await db.commit()
    key, registered = await resolve_chat_key(db, agent, access, resolve_llm_api_key_for_agent)
    assert key == "default" and not registered


async def configured(
    db: AsyncSession, agent: Agent, access: AgentCredentialAccess, model: Model
) -> AgentConfig:
    key, bindings = await resolve_chat_key(db, agent, access, resolve_llm_api_key_for_agent)
    cfg = AgentConfig(
        org_context=access.context,
        provider=model.provider,
        model_name=model.model_name,
        model_id=str(model.id),
        api_key=key,
        base_url=model.base_url,
        system_prompt="",
        tools_config=[],
        thread_id="mock",
    )
    apply_bindings(cfg, bindings)
    return cfg


async def test_prepared_route_rechecks_version_before_sending(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    import openai

    from app.agent_runtime.runtime.models import _build_model_candidates
    from app.exceptions import AppError
    from app.llm_gateway.lifetime import model_lifetime
    from app.llm_gateway.middleware import invoke_with_fallback
    from tests.llm_gateway.fakes import Notes, Provider

    notes = Notes()
    monkeypatch.setattr("app.llm_gateway.credentials.PostgresLedger", lambda **_: notes)
    agent, access, model = await actors(db)
    first = await add_route(db, model, "first", 1)
    await add_route(db, model, "other", 2)
    cfg = await configured(db, agent, access, model)
    wire = Provider(401).install(monkeypatch)
    async with model_lifetime():
        main, *backups = _build_model_candidates(cfg)
        with pytest.raises(openai.AuthenticationError):
            await invoke_with_fallback(main, backups, lambda candidate: candidate.ainvoke("hi"))
        assert [headers["authorization"] for _, _, headers in wire.sent] == [
            "Bearer first",
            "Bearer other",
        ]
        assert [outcome.failure.status for outcome in notes.closed if outcome.failure] == [401, 401]
        first.row_version += 1
        await db.commit()
        wire.sent.clear()
        with pytest.raises(AppError) as stale:
            await main.ainvoke("hi")
        assert stale.value.code == "llm_route_changed"
        assert not wire.sent


@pytest.mark.parametrize("owner", ["registered route", "person", "company"])
async def test_a_key_that_expires_during_a_run_is_not_sent(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, owner: str
) -> None:
    from app.agent_runtime.runtime.models import _build_model_candidates
    from app.credentials import boundary
    from app.exceptions import AppError
    from app.llm_gateway.lifetime import model_lifetime
    from tests.agent_runtime.test_company_llm_credential import _company_key, _personal_key
    from tests.llm_gateway.fakes import ANSWERS, Notes, Provider

    notes = Notes()
    monkeypatch.setattr("app.llm_gateway.credentials.PostgresLedger", lambda **_: notes)
    monkeypatch.setitem(ANSWERS, "api", ANSWERS["openai"])
    agent, access, model = await actors(db)
    if owner == "registered route":
        route = await add_route(db, model, "last-day", 1)
        key = await db.get_one(Credential, route.credential_id)
    elif owner == "person":
        key = await _personal_key(db, "sk-last-day")
        agent.llm_credential_id, agent.llm_credential = key.id, key
    else:
        key = await _company_key(db, "sk-last-day", orgs=(TEST_ORG_ID,))
        model.default_credential_id = key.id
    key.expires_on = datetime.now(UTC).date() + timedelta(days=1)
    await db.commit()
    cfg = await configured(db, agent, access, model)
    cfg.resolved_model_credential_id = str(key.id)
    wire = Provider("ok").install(monkeypatch)
    later = SimpleNamespace(now=lambda zone: datetime.now(zone) + timedelta(days=2))
    async with model_lifetime():
        main = _build_model_candidates(cfg)[0]
        await main.ainvoke("hi")
        assert len(wire.sent) == 1
        monkeypatch.setattr(boundary, "datetime", later)
        with pytest.raises(AppError) as refused:
            await main.ainvoke("hi")
    assert (refused.value.code, refused.value.status) == ("credential_expired", 403)
    assert len(wire.sent) == 1


async def test_room_rechecks_every_registered_key_and_route(db: AsyncSession) -> None:
    from app.agent_runtime.room_model_connections import (
        recheck_model_connections,
        room_model_connections,
    )
    from app.authz.company_catalog import MODEL_ORGS_KEY
    from app.exceptions import AppError

    agent, access, model = await actors(db)
    await add_route(db, model, "first", 1)
    other = await add_route(db, model, "other", 2)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    tenant.settings = with_designation(tenant.settings, MODEL_ORGS_KEY, model.id, [TEST_ORG_ID])
    await db.commit()
    cfg = await configured(db, agent, access, model)
    pins = room_model_connections(cfg)
    assert pins[-1].credential_id == other.credential_id
    await recheck_model_connections(db, agent, access, pins)
    other.enabled = False
    await db.commit()
    with pytest.raises(AppError):
        await recheck_model_connections(db, agent, access, pins)


async def test_single_service_call_picks_first_healthy_authorized_route(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:

    import openai

    from app.llm_gateway.contracts import CallSpec, Failure, LLMErrorKind, NullLedger
    from app.llm_gateway.credentials import auxiliary_chat, model_route
    from app.llm_gateway.health import RouteHealth
    from tests.llm_gateway.fakes import Provider

    _, _, model = await actors(db)
    await add_route(db, model, "other-org", 1, granted=False)
    first = await add_route(db, model, "first", 2)
    await add_route(db, model, "second", 3)
    await add_route(db, model, "third", 4)
    model.default_credential_id = first.credential_id
    await db.commit()
    spec = CallSpec("model_routing", TEST_TENANT_ID, TEST_ORG_ID, TEST_USER_ID)
    route = model_route(model, "first", credential_id=first.credential_id)
    for _ in range(5):
        await RouteHealth().record(route, Failure(LLMErrorKind.AUTH, status=401))
    wire = Provider(401).install(monkeypatch)
    async with auxiliary_chat(spec, route, ledger=NullLedger()) as chat:
        with pytest.raises(openai.AuthenticationError):
            await chat.ainvoke("hi")
    assert [headers["authorization"] for _, _, headers in wire.sent] == ["Bearer second"]


def test_saved_lease_pins_single_registered_route_without_invalidating_legacy_runs() -> None:
    from dataclasses import replace
    from types import SimpleNamespace
    from typing import cast

    from app.agent_runtime.lease_model_factory import LeaseModelSpec, PreparedModel
    from app.agent_runtime.prepared_run_inputs import PreparationInputs
    from app.agent_runtime.prepared_run_participants import _route_digests
    from app.llm_gateway.attempts import Limits
    from app.llm_gateway.contracts import Route

    def fingerprint(route: Route) -> dict[str, str]:
        gateway = PreparedModel(route, "chat", Limits(), {}, "v1")
        spec = LeaseModelSpec("openai", "company", "fixture", gateway=gateway)
        return _route_digests(cast(PreparationInputs, SimpleNamespace(model=spec, subagents=())))

    legacy = Route("openai", "company", "fixture", credential_id=uuid4())
    assert fingerprint(legacy) == {}
    registered = replace(legacy, registration_id=uuid4(), registration_version=1)
    before = fingerprint(registered)
    assert before
    assert fingerprint(replace(registered, registration_version=2)) != before
    assert fingerprint(replace(registered, registration_id=uuid4())) != before
