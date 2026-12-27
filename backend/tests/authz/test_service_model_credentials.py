from uuid import UUID

import pytest
from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import tenant_encryption
from app.models.credential import Credential
from app.models.organization import Tenant
from app.models.system_llm_setting import SystemLlmSetting
from app.services import system_credential_resolver as resolver
from app.services.tenants.company_llm_settings import read_llm_settings
from app.tenancy.admin_context import TenantAdminContext
from tests.authz.d04_support import seed_scope
from tests.authz.e07_support import credential, foreign_tenant, platform_llm, set_limit
from tests.authz.e09_support import MEMBER
from tests.authz.unit_scope_fixture import TEST_TENANT_ID


@pytest.fixture
async def company(db: AsyncSession) -> Tenant:
    await seed_scope(db)
    return await db.get_one(Tenant, TEST_TENANT_ID)


async def _change_status(db: AsyncSession, key_id: UUID, status: str) -> None:
    await db.execute(
        update(Credential)
        .where(Credential.id == key_id)
        .values(status=status)
        .execution_options(synchronize_session=False)
    )
    await db.commit()


async def _forbid_open(*_args: object) -> None:
    pytest.fail("The rejected service credential must stay encrypted")


@pytest.mark.parametrize("scope", ["platform", "company", "inherited"])
async def test_stored_service_setting_survives_key_disable_and_reactivation(
    db: AsyncSession, company: Tenant, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    other = await credential(db, tenant_id=None, key="other")
    chosen = await credential(
        db, tenant_id=company.id if scope == "company" else None, key="chosen"
    )
    await platform_llm(db, other.id if scope == "company" else chosen.id)
    if scope == "company":
        db.add(
            SystemLlmSetting(
                role="text_primary",
                tenant_id=company.id,
                credential_id=chosen.id,
                model_name="company",
            )
        )
        await db.commit()
    tenant_id = None if scope == "platform" else company.id
    monkeypatch.setitem(resolver.PROVIDER_API_KEY_MAP, "openai", "environment")
    before = await resolver.resolve_system_model(db, "text_primary", tenant_id=tenant_id)
    assert before.credential_id == chosen.id and before.api_key == "chosen"

    await _change_status(db, chosen.id, "disabled")
    with monkeypatch.context() as blocked:
        blocked.setattr(resolver, "open_values", _forbid_open)
        with pytest.raises(resolver.SystemModelNotConfiguredError) as refused:
            await resolver.resolve_system_model(db, "text_primary", tenant_id=tenant_id)
        assert refused.value.role == "text_primary"
        settings = await read_llm_settings(db, TenantAdminContext(company, MEMBER, "admin", ()))
        view = next(item for item in settings.items if item.role == "text_primary")
        assert (view.credential_id, view.credential_name) == (chosen.id, chosen.name)

    await _change_status(db, chosen.id, "active")
    assert await resolver.resolve_system_model(db, "text_primary", tenant_id=tenant_id) == before


@pytest.mark.parametrize("scope", ["company", "platform"])
async def test_service_model_never_substitutes_a_disabled_explicit_key(
    db: AsyncSession, company: Tenant, monkeypatch: pytest.MonkeyPatch, scope: str
) -> None:
    other = await credential(db, tenant_id=None, key="other")
    chosen = await credential(
        db, tenant_id=company.id if scope == "company" else None, key="chosen"
    )
    monkeypatch.setitem(resolver.PROVIDER_API_KEY_MAP, "openai", "environment")

    async def open_key(key_id: UUID | None) -> tuple[str | None, str | None, UUID | None]:
        return await resolver.open_model_credential(
            db, credential_id=key_id, provider="openai", tenant=company
        )

    assert await open_key(chosen.id) == ("chosen", None, chosen.id)
    await _change_status(db, chosen.id, "disabled")
    with monkeypatch.context() as blocked:
        blocked.setattr(resolver, "open_values", _forbid_open)
        assert await open_key(chosen.id) == (None, None, None)
        assert await resolver.open_model_key(
            db, credential_id=chosen.id, provider="openai", tenant=company
        ) == (None, None)
    assert await open_key(None) == ("other", None, other.id)
    await _change_status(db, chosen.id, "active")
    assert await open_key(chosen.id) == ("chosen", None, chosen.id)


async def test_disallowed_credential_never_opens(
    db: AsyncSession, company: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = await credential(db, tenant_id=await foreign_tenant(db))
    platform = await credential(db, tenant_id=None)
    own = await credential(db, tenant_id=company.id)
    await set_limit(db, allow_system_models=False)
    monkeypatch.setattr(resolver, "open_values", _forbid_open)
    for key_id, provider in (
        (other.id, "openai"),
        (platform.id, "openai"),
        (None, "openai"),
        (own.id, "anthropic"),
    ):
        assert await resolver.open_model_credential(
            db, credential_id=key_id, provider=provider, tenant=company
        ) == (None, None, None)


async def test_bound_key_is_not_sent_to_another_endpoint(db: AsyncSession, company: Tenant) -> None:
    selected = await credential(db, tenant_id=company.id)
    selected.definition_key = "openai_compatible"
    selected.allowed_hosts = ["*.example.test"]
    url = "https://models.example.test/v1"
    await tenant_encryption.seal(selected, {"api_key": "chosen", "base_url": url}, db=db)
    await db.commit()

    async def resolve(endpoint: str | None) -> tuple[str | None, str | None, UUID | None]:
        return await resolver.open_model_credential(
            db,
            credential_id=selected.id,
            provider=selected.definition_key,
            tenant=company,
            model_base_url=endpoint,
        )

    for endpoint in (None, url + "/"):
        assert await resolve(endpoint) == ("chosen", url, selected.id)
    for endpoint in ("https://other.example.test/v1", url + "/other", "https://invalid.example/v1"):
        assert await resolve(endpoint) == (None, None, None)
    selected.allowed_hosts = ["unrelated.example.test"]
    await db.commit()
    assert await resolve(url) == (None, None, None)


async def test_a_missing_required_key_cannot_reach_a_provider_default(
    db: AsyncSession, company: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = await credential(db, tenant_id=None)
    await tenant_encryption.seal(selected, {}, db=db)
    await platform_llm(db, selected.id)
    monkeypatch.setitem(resolver.PROVIDER_API_KEY_MAP, "openai", "environment")
    with pytest.raises(resolver.SystemModelNotConfiguredError):
        await resolver.resolve_system_model(db, "text_primary", tenant_id=company.id)
    assert await resolver.open_model_credential(
        db, credential_id=selected.id, provider="openai", tenant=company
    ) == (None, None, None)


async def test_an_explicit_compatible_endpoint_can_be_keyless(
    db: AsyncSession, company: Tenant
) -> None:
    selected = await credential(db, tenant_id=None)
    selected.definition_key = "openai_compatible"
    url = "http://models.example.test/v1"
    await tenant_encryption.seal(selected, {"base_url": url}, db=db)
    await platform_llm(db, selected.id)
    role = await resolver.resolve_system_model(db, "text_primary", tenant_id=company.id)
    assert (role.api_key, role.base_url, role.credential_id) == (None, url, selected.id)
    assert await resolver.open_model_key(
        db, credential_id=selected.id, provider="openai_compatible", tenant=company
    ) == (None, url)


@pytest.mark.parametrize("explicit", [True, False])
async def test_default_destination_and_allowed_hosts_apply_to_explicit_and_automatic_keys(
    db: AsyncSession, company: Tenant, explicit: bool
) -> None:
    selected = await credential(db, tenant_id=None, key="service")
    selected.definition_key = "google_genai"
    await db.commit()

    async def resolve(endpoint: str | None) -> tuple[str | None, str | None, UUID | None]:
        return await resolver.open_model_credential(
            db,
            credential_id=selected.id if explicit else None,
            provider="google",
            tenant=company,
            model_base_url=endpoint,
        )

    official = "https://generativelanguage.googleapis.com"
    proxy = "https://proxy.example.test/v1"
    assert await resolve(None) == ("service", None, selected.id)
    assert await resolve(official) == ("service", None, selected.id)
    assert await resolve(proxy) == (None, None, None)
    await db.execute(
        update(Credential)
        .where(Credential.id == selected.id)
        .values(allowed_hosts=["proxy.example.test"])
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    assert await resolve(None) == (None, None, None)
    assert await resolve(official) == (None, None, None)
    assert await resolve(proxy) == ("service", None, selected.id)
    assert await resolve("http://proxy.example.test/v1") == (None, None, None)


async def test_only_a_model_credential_can_be_opened_for_a_service(
    db: AsyncSession, company: Tenant, monkeypatch: pytest.MonkeyPatch
) -> None:
    selected = await credential(db, tenant_id=None)
    selected.definition_key = "tavily"
    await platform_llm(db, selected.id)
    monkeypatch.setattr(resolver, "open_values", _forbid_open)
    with pytest.raises(resolver.SystemModelNotConfiguredError):
        await resolver.resolve_system_model(db, "text_primary", tenant_id=company.id)
    assert await resolver.open_model_credential(
        db, credential_id=selected.id, provider="tavily", tenant=company
    ) == (None, None, None)


@pytest.mark.parametrize("change", ["missing", "suspended", "deletion_scheduled", "disallowed"])
async def test_platform_inheritance_requires_a_current_company_permission(
    db: AsyncSession, company: Tenant, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    platform = await credential(db, tenant_id=None)
    await platform_llm(db, platform.id)
    tenant_id = company.id
    if change == "missing":
        tenant_id = UUID(int=99)
        company = Tenant(id=tenant_id, status="active", limits={})
    else:
        values = (
            {"limits": {"allow_system_models": False}}
            if change == "disallowed"
            else {"status": change}
        )
        await db.execute(
            update(Tenant)
            .where(Tenant.id == tenant_id)
            .values(**values)
            .execution_options(synchronize_session=False)
        )
        await db.commit()

    with monkeypatch.context() as blocked:
        blocked.setattr(resolver, "open_values", _forbid_open)
        with pytest.raises(resolver.SystemModelNotConfiguredError):
            await resolver.resolve_system_model(db, "text_primary", tenant_id=tenant_id)
        for key_id in (None, platform.id):
            assert await resolver.open_model_credential(
                db, credential_id=key_id, provider="openai", tenant=company
            ) == (None, None, None)

    operator = await resolver.resolve_system_model(db, "text_primary", tenant_id=None)
    assert operator.credential_id == platform.id


@pytest.mark.parametrize("model_name", [None, "current"])
async def test_a_changed_company_selection_cannot_reuse_the_old_role_or_platform_key(
    db: AsyncSession, company: Tenant, monkeypatch: pytest.MonkeyPatch, model_name: str | None
) -> None:
    old = await credential(db, tenant_id=None)
    await platform_llm(db, old.id)
    current = await credential(db, tenant_id=company.id)
    current.status = "disabled"
    slot = SystemLlmSetting(
        tenant_id=company.id, role="text_primary", credential_id=old.id, model_name="old"
    )
    db.add(slot)
    await db.commit()
    assert (
        await resolver.resolve_system_model(db, "text_primary", tenant_id=company.id)
    ).credential_id == old.id
    await db.execute(
        update(SystemLlmSetting)
        .where(SystemLlmSetting.id == slot.id)
        .values(credential_id=current.id, model_name=model_name)
        .execution_options(synchronize_session=False)
    )
    await db.commit()
    monkeypatch.setattr(resolver, "open_values", _forbid_open)
    with pytest.raises(resolver.SystemModelNotConfiguredError):
        await resolver.resolve_system_model(db, "text_primary", tenant_id=company.id)


async def test_an_unlisted_host_cannot_replace_a_provider_default_in_the_key(
    db: AsyncSession, company: Tenant
) -> None:
    selected = await credential(db, tenant_id=None)
    url = "https://unlisted.example.test/v1"
    await tenant_encryption.seal(selected, {"api_key": "service", "base_url": url}, db=db)
    await platform_llm(db, selected.id)
    with pytest.raises(resolver.SystemModelNotConfiguredError):
        await resolver.resolve_system_model(db, "text_primary", tenant_id=company.id)
    selected.allowed_hosts = ["unlisted.example.test"]
    await db.commit()
    restored = await resolver.resolve_system_model(db, "text_primary", tenant_id=company.id)
    assert restored.base_url == url
