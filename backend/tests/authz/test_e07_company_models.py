"""E-07 ``/api/tenants/{id}/models``: company models and designation (9.7, S07)."""

from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import verify_csrf
from app.models.model import Model
from app.models.organization import Tenant
from app.services import model_input_limits, model_service
from tests.authz.d04_support import OTHER_ORG_ID, seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e07_support import (
    TENANT,
    company_model,
    enforced,
    foreign_tenant,
    platform_model,
    stored,
)
from tests.authz.e09_support import MEMBER, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID

MODELS = f"{TENANT}/models"
NEW = {"provider": "openai_compatible", "model_name": "qwen-72b", "display_name": "사내 Qwen"}


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI):
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


async def test_member_is_refused_and_foreign_company_is_404(client: AsyncClient) -> None:
    member = await client.get(MODELS)
    assert member.status_code == 403
    assert member.json()["error"]["code"] == "permission_required"
    assert (await client.get(f"/api/tenants/{uuid4()}/models")).status_code == 404


async def test_admin_creates_a_designated_company_model(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    platform = await platform_model(db)
    foreign = await company_model(db, await foreign_tenant(db), "Foreign")
    created = await client.post(MODELS, json={**NEW, "allowed_org_ids": [str(TEST_ORG_ID)]})
    assert created.status_code == 201, created.text
    body = created.json()
    assert (body["source"], body["allowed_org_ids"]) == ("company", [str(TEST_ORG_ID)])
    row = await db.get(Model, UUID(body["id"]), populate_existing=True)
    assert row is not None and row.tenant_id == TEST_TENANT_ID
    listed = {item["id"]: item for item in (await client.get(MODELS)).json()["items"]}
    assert str(foreign.id) not in listed
    assert listed[str(platform.id)]["allowed_org_ids"] is None
    assert listed[body["id"]]["company_enabled"] is True
    events = [e.action for e in await actions(body["id"])]
    assert events == ["tenant.catalog_update"]
    assert body["id"] not in {str(m["id"]) for m in await model_service.list_models(db)}
    assert await model_service.resolve_model(db, "사내 Qwen", strict=True) is None


async def test_a_company_model_gets_the_known_input_limit_until_one_is_typed(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    limits = {"qwen-known": 200_000, "qwen-typed": 200_000, "qwen-long": 1_000_000}
    listed = {name: {"max_input_tokens": limit} for name, limit in limits.items()}
    monkeypatch.setattr(model_input_limits, "_LIBRARIES", {"openai": listed})
    for name, typed, saved, renamed in (
        ("qwen-known", None, 200_000, 1_000_000),
        ("qwen-typed", 50_000, 50_000, 50_000),
    ):
        body = {**NEW, "model_name": name, "context_window": typed}
        created = await client.post(MODELS, json=body)
        assert created.status_code == 201, created.text
        row = await db.get_one(Model, UUID(created.json()["id"]))
        assert row.context_window == saved
        changed = await client.patch(f"{MODELS}/{row.id}", json={"model_name": "qwen-long"})
        assert changed.status_code == 200, changed.text
        await db.refresh(row)
        assert row.context_window == renamed
        blank = await client.patch(f"{MODELS}/{row.id}", json={"context_window": None})
        assert blank.status_code == 200, blank.text
        await db.refresh(row)
        assert row.context_window == 1_000_000
        assert (await client.delete(f"{MODELS}/{row.id}")).status_code == 204


async def test_a_company_vector_model_takes_an_input_limit_once_it_chats(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    listed = {"qwen-known": {"max_input_tokens": 200_000}}
    monkeypatch.setattr(model_input_limits, "_LIBRARIES", {"openai": listed})
    vectors = {"model_name": "qwen-known", "kind": "embedding", "embedding_dimensions": 8}
    created = await client.post(MODELS, json={**NEW, **vectors})
    assert created.status_code == 201, created.text
    row = await db.get_one(Model, UUID(created.json()["id"]))
    assert row.context_window is None
    to_chat = {"kind": "chat", "embedding_dimensions": None}
    changed = await client.patch(f"{MODELS}/{row.id}", json=to_chat)
    assert changed.status_code == 200, changed.text
    await db.refresh(row)
    assert row.context_window == 200_000


async def test_platform_models_only_take_a_designation(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    platform = await platform_model(db)
    path = f"{MODELS}/{platform.id}"
    renamed = await client.patch(path, json={"display_name": "mine"})
    assert renamed.status_code == 403
    narrowed = await client.patch(path, json={"allowed_org_ids": [str(OTHER_ORG_ID)]})
    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json()["allowed_org_ids"] == [str(OTHER_ORG_ID)]
    reset = await client.patch(path, json={"allowed_org_ids": None})
    assert reset.json()["allowed_org_ids"] is None
    assert (await client.delete(path)).status_code == 403


async def test_designation_and_foreign_models_are_404(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    other = await foreign_tenant(db)
    stranger = await client.post(MODELS, json={**NEW, "allowed_org_ids": [str(uuid4())]})
    assert stranger.status_code == 404
    foreign = await company_model(db, other, "Foreign")
    assert (
        await client.patch(f"{MODELS}/{foreign.id}", json={"display_name": "x"})
    ).status_code == 404
    assert (await client.delete(f"{MODELS}/{foreign.id}")).status_code == 404


async def test_one_default_per_company_and_delete(client: AsyncClient, db: AsyncSession) -> None:
    await make_admin(db)
    first = (await client.post(MODELS, json={**NEW, "is_default": True})).json()
    second = await client.post(
        MODELS, json={**NEW, "model_name": "b", "display_name": "B", "is_default": True}
    )
    assert second.status_code == 201
    row = await db.get(Model, UUID(first["id"]), populate_existing=True)
    assert row is not None and row.is_default is False
    deleted = await client.delete(f"{MODELS}/{first['id']}")
    assert deleted.status_code == 204
    tenant = await db.get(Tenant, TEST_TENANT_ID, populate_existing=True)
    assert tenant is not None and first["id"] not in tenant.settings.get("model_orgs", {})


async def test_enforced_create_fans_out_to_designated_org_only(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    with enforced(test_app, monkeypatch) as store:
        created = await client.post(MODELS, json={**NEW, "allowed_org_ids": [str(TEST_ORG_ID)]})
        assert created.status_code == 201, created.text
        obj = f"llm_model:{created.json()['id']}"
        assert (f"organization:{TEST_ORG_ID}#member", "consumer", obj) in stored(store)
        assert (f"organization:{OTHER_ORG_ID}#member", "consumer", obj) not in stored(store)
        moved = await client.patch(
            f"{MODELS}/{created.json()['id']}", json={"allowed_org_ids": [str(OTHER_ORG_ID)]}
        )
        assert moved.status_code == 200, moved.text
        assert (f"organization:{TEST_ORG_ID}#member", "consumer", obj) not in stored(store)
        assert (f"organization:{OTHER_ORG_ID}#member", "consumer", obj) in stored(store)


async def test_company_prompt_cache_migration_and_reset(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.config import settings
    from app.services.tenants.prompt_cache import selected_orgs

    path = f"{MODELS}/prompt-cache"
    monkeypatch.setattr(settings, "openai_prompt_cache_org_ids", {TEST_ORG_ID, uuid4()})
    assert (await client.put(path, json={"org_ids": []})).status_code == 403
    await make_admin(db)
    view = (await client.get(MODELS)).json()["prompt_cache"]
    assert view["source"] == "installation" and view["org_ids"] == [str(TEST_ORG_ID)]

    async def save(ids, version):
        return await client.put(path, json={"org_ids": ids}, headers={"If-Match": f'"{version}"'})

    assert (await save([str(uuid4())], view["updated_at"])).status_code == 404
    off = await save([], view["updated_at"])
    assert off.status_code == 200, off.text
    version = off.json()["updated_at"]
    assert off.json()["source"] == "company" and off.json()["org_ids"] == []
    tenant = await db.get(Tenant, TEST_TENANT_ID, populate_existing=True)
    assert tenant is not None and TEST_ORG_ID not in selected_orgs(tenant.settings)
    assert (await save([], version)).json()["updated_at"] == version
    assert (await save(None, view["updated_at"])).status_code == 409
    restored = await save(None, version)
    assert restored.json()["org_ids"] == [str(TEST_ORG_ID)]
    await db.refresh(tenant)
    assert TEST_ORG_ID in selected_orgs(tenant.settings)


async def test_company_model_retirement_uses_a_current_version_and_an_available_model(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    original = await company_model(db, TEST_TENANT_ID, "Legacy")
    available = await platform_model(db, "New")
    foreign = await company_model(db, await foreign_tenant(db), "Other")
    path = f"{MODELS}/{original.id}"
    models = (await client.get(MODELS)).json()["items"]
    first = next(item for item in models if item["id"] == str(original.id))
    headers = {"If-Match": first["version"]}
    update = {
        "cost_per_cache_read_token": 0,
        "cost_per_cache_write_token": 0.000002,
        "retires_on": "2040-06-30",
        "successor_model_id": str(available.id),
    }
    with monkeypatch.context() as live:
        live.delitem(test_app.dependency_overrides, verify_csrf)
        rejected = await client.patch(path, headers=headers, json=update)
        assert rejected.status_code == 403 and rejected.json()["error"]["code"] == "csrf_mismatch"
    assert (await client.patch(path, json=update)).status_code == 409
    invalid = {**update, "successor_model_id": str(foreign.id)}
    assert (await client.patch(path, headers=headers, json=invalid)).status_code == 422
    saved = await client.patch(path, headers=headers, json=update)
    assert saved.status_code == 200, saved.text
    assert saved.json()["successor_model_id"] == str(available.id)
    assert saved.json()["cost_per_cache_read_token"] == 0
    assert saved.json()["version"] != first["version"]
    event = next(row for row in await actions(original.id) if row.action == "tenant.catalog_update")
    assert event.event_metadata and event.event_metadata["change"] == "model_update"
    assert set(update) <= set(event.event_metadata["changed_fields"])
    assert (await client.patch(path, headers=headers, json=update)).status_code == 409
    again = (await client.get(MODELS)).json()["items"]
    persisted = next(item for item in again if item["id"] == str(original.id))
    assert (
        persisted["version"] == saved.json()["version"]
        and persisted["retires_on"] == update["retires_on"]
    )
