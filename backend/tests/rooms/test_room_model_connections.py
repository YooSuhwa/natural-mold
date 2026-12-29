from dataclasses import replace
from uuid import UUID, uuid4

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.credential_access import AgentCredentialAccess
from app.agent_runtime.credential_resolution import (
    _company_usable,
    llm_credential_delegated,
    resolve_llm_api_key_for_agent,
    resolved_llm_credential_id,
    resolved_llm_credential_version,
)
from app.agent_runtime.fallback_credentials import bind_fallback_credentials
from app.agent_runtime.room_model_connections import (
    recheck_model_connections,
    room_model_connections,
)
from app.agent_runtime.runtime_config import AgentConfig
from app.authz.company_catalog import CREDENTIAL_ORGS_KEY, with_designation
from app.exceptions import AppError
from app.models.agent import Agent
from app.models.credential import Credential
from app.models.model import Model
from app.models.organization import Tenant
from app.services.agent_invocation_service import resolve_fallback_chain
from tests.authz.e01_support import seed
from tests.authz.f05_support import CALLER, OWNER, enforce, identity, loaded, secret, shared_agent
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID, unit_context


async def _config(db: AsyncSession, agent: Agent, access: AgentCredentialAccess) -> AgentConfig:
    agent = await loaded(db, agent)
    key = await resolve_llm_api_key_for_agent(db, agent, access)
    fallbacks = await bind_fallback_credentials(
        db,
        await resolve_fallback_chain(db, agent.model_fallback_list),
        agent,
        access,
        record_credential_ids=True,
    )
    return AgentConfig(
        org_context=access.context,
        thread_id=str(uuid4()),
        provider=agent.model.provider,
        model_name=agent.model.model_name,
        model_id=str(agent.model_id),
        api_key=key,
        base_url=agent.model.base_url,
        system_prompt="fixture",
        tools_config=[],
        llm_credential_id=str(agent.llm_credential_id) if agent.llm_credential_id else None,
        resolved_model_credential_id=resolved_llm_credential_id(),
        resolved_model_credential_version=resolved_llm_credential_version(),
        model_default_credential_id=str(agent.model.default_credential_id)
        if agent.model.default_credential_id
        else None,
        model_fallback_chain=fallbacks,
    )


@pytest.mark.parametrize(("mode", "account"), [("fixed", OWNER), ("per_user", CALLER)])
async def test_recheck_uses_the_bound_account_and_never_selects_secrets(
    db: AsyncSession,
    mode: str,
    account: UUID,
) -> None:
    await seed(db)
    agent = await shared_agent(db, mode=mode)
    chosen = await secret(db, account, "synthetic-chosen", "openai")
    other = await secret(db, CALLER if account == OWNER else OWNER, "synthetic-other", "openai")
    access = AgentCredentialAccess(unit_context(CALLER), identity(agent))
    cfg = await _config(db, agent, access)
    pins = room_model_connections(cfg)
    assert pins[0].credential_id == chosen.id
    statements: list[str] = []
    engine = db.get_bind()

    def collect(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", collect)
    try:
        await recheck_model_connections(db, agent, access, pins)
        with pytest.raises(AppError):
            await recheck_model_connections(
                db,
                agent,
                access,
                (
                    replace(
                        pins[0],
                        credential_version=other.updated_at.isoformat(),
                        credential_id=other.id,
                    ),
                ),
            )
        assert all(
            "data_encrypted" not in s and "key_id" not in s and "tenants.data_keys" not in s
            for s in statements
        )
    finally:
        event.remove(engine, "before_cursor_execute", collect)
    chosen.data_encrypted = "rotated-synthetic"
    await db.commit()
    with pytest.raises(AppError):
        await recheck_model_connections(db, agent, access, pins)


async def test_exact_fallback_credential_and_route_must_still_be_authorized(
    db: AsyncSession,
) -> None:
    await seed(db)
    agent = await shared_agent(db)
    await secret(db, CALLER, "synthetic-main", "openai")
    alt = await secret(db, CALLER, "synthetic-fallback", "anthropic")
    destination = "https://example.invalid/internal-private-path"
    model = Model(
        provider="anthropic",
        model_name="alternate",
        display_name="synthetic",
        base_url=destination,
        default_credential_id=alt.id,
    )
    db.add(model)
    await db.flush()
    agent.model_fallback_list = [str(model.id)]
    await db.commit()
    access = AgentCredentialAccess(unit_context(CALLER), identity(agent))
    pins = room_model_connections(await _config(db, agent, access))
    assert len(pins) == 2 and pins[1].credential_id == alt.id and destination not in repr(pins)
    await recheck_model_connections(db, agent, access, pins)
    model.base_url = "https://example.invalid/different-path"
    await db.commit()
    with pytest.raises(AppError):
        await recheck_model_connections(db, agent, access, pins)
    model.base_url = destination
    agent.model_fallback_list = []
    await db.commit()
    with pytest.raises(AppError):
        await recheck_model_connections(db, agent, access, pins)
    agent.model_fallback_list = [str(model.id)]
    model.default_credential_id = None
    await db.commit()
    with pytest.raises(AppError):
        await recheck_model_connections(db, agent, access, pins)


async def test_delegated_key_requires_a_fresh_grant(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    await seed(db)
    agent = await shared_agent(db)
    delegated = await secret(db, OWNER, "synthetic-grant", "openai")
    agent.llm_credential_id = delegated.id
    await db.commit()
    allow_model = (f"user:{CALLER}", "can_use", f"llm_model:{agent.model_id}")
    allow_credential = (f"user:{CALLER}", "can_use", f"credential:{delegated.id}")
    monkeypatch.setattr("app.authz.runtime._current", enforce(allow_model, allow_credential))
    access = AgentCredentialAccess(unit_context(CALLER), identity(agent))
    pins = room_model_connections(await _config(db, agent, access))
    await recheck_model_connections(db, agent, access, pins)
    assert not await llm_credential_delegated(delegated, agent, access, authz=enforce(allow_model))
    monkeypatch.setattr("app.authz.runtime._current", enforce(allow_model))
    with pytest.raises(AppError):
        await recheck_model_connections(db, agent, access, pins)


async def test_company_credential_loses_organization_designation(db: AsyncSession) -> None:
    from tests.agent_runtime.test_company_llm_credential import _company_key

    await seed(db)
    agent = await shared_agent(db)
    key = await _company_key(db, "room-fixture", orgs=(TEST_ORG_ID,))
    access = AgentCredentialAccess(unit_context(CALLER), identity(agent))
    pins = room_model_connections(await _config(db, agent, access))
    assert pins[0].credential_id == key.id
    assert not await _company_usable(db, key, agent, access, authz=enforce())
    await recheck_model_connections(db, agent, access, pins)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.settings = with_designation(tenant.settings, CREDENTIAL_ORGS_KEY, key.id, ())
    await db.commit()
    with pytest.raises(AppError):
        await recheck_model_connections(db, agent, access, pins)


async def test_keyless_model_follows_the_scripted_development_flag(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import settings

    await seed(db)
    agent = await shared_agent(db)
    model = await db.get(Model, agent.model_id)
    assert model is not None
    model.provider = "e2e_scripted"
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", True)
    await db.commit()
    access = AgentCredentialAccess(unit_context(CALLER), identity(agent))
    pins = room_model_connections(await _config(db, agent, access))
    assert pins[0].credential_id is None
    await recheck_model_connections(db, agent, access, pins)
    monkeypatch.setattr(settings, "e2e_scripted_model_enabled", False)
    with pytest.raises(AppError):
        await recheck_model_connections(db, agent, access, pins)


async def test_unattended_allowlist_filters_every_primary_candidate_before_decryption(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent_runtime import credential_resolution as resolver

    await seed(db)
    agent = await shared_agent(db, mode="fixed")
    approved = await secret(db, OWNER, "synthetic-approved", "openai")
    unapproved = await secret(db, OWNER, "synthetic-newer", "openai")
    agent.llm_credential_id = unapproved.id
    await db.commit()
    agent = await loaded(db, agent)
    allowed = {approved.id}
    monkeypatch.setattr(AgentCredentialAccess, "allowed_connections", property(lambda _: allowed))
    access = AgentCredentialAccess(unit_context(OWNER), identity(agent))
    opened: list[UUID] = []
    original = resolver._decrypt_api_key

    async def observed(credential: Credential, *, redaction: bool = False) -> str | None:
        assert not redaction
        opened.append(credential.id)
        return await original(credential, redaction=redaction)

    monkeypatch.setattr(resolver, "_decrypt_api_key", observed)
    assert await resolve_llm_api_key_for_agent(db, agent, access) == "synthetic-approved"
    assert opened == [approved.id]
    allowed.clear()
    with pytest.raises(resolver.LLMCredentialRequiredError):
        await resolve_llm_api_key_for_agent(db, agent, access)
    assert opened == [approved.id]
