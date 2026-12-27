from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.dependencies import verify_csrf
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_metrics import ConversationRunMetrics
from app.models.organization import Organization, Tenant
from app.models.spend_event import SpendEvent
from tests.authz.d04_support import OTHER_ORG_ID, seed_scope
from tests.authz.e01_support import add_agent
from tests.authz.e07_support import TENANT, company_model, foreign_tenant, platform_model, set_limit
from tests.authz.e08_support import add_conversation
from tests.authz.e09_support import MEMBER, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID

POLICY = f"{TENANT}/model-routing"
SUMMARY = f"{POLICY}/summary"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI):
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


async def test_only_company_catalog_managers_see_or_change_routing(client: AsyncClient) -> None:
    for path in (POLICY, SUMMARY):
        assert (await client.get(path)).status_code == 403
    assert (await client.put(POLICY, json={"mode": "off"})).status_code == 403


async def test_enabling_routing_requires_csrf_even_for_the_catalog_manager(
    client: AsyncClient, db: AsyncSession, test_app: FastAPI, monkeypatch: pytest.MonkeyPatch
) -> None:
    await make_admin(db)
    light = await platform_model(db, "Light")
    version = (await client.get(POLICY)).headers["etag"]
    monkeypatch.delitem(test_app.dependency_overrides, verify_csrf)
    change = await client.put(
        POLICY, json={"mode": "on", "light_model_id": str(light.id)}, headers={"If-Match": version}
    )
    assert change.status_code == 403 and change.json()["error"]["code"] == "csrf_mismatch"
    assert (await client.get(POLICY)).json()["mode"] == "off"


async def test_routing_defaults_to_off_and_keeps_stale_writes_out(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    light = await platform_model(db, "Light")
    heavy = await platform_model(db, "Heavy")
    original = await client.get(POLICY)
    assert original.status_code == 200, original.text
    assert original.json()["mode"] == "off"
    assert str(light.id) in [m["id"] for m in original.json()["models"]]
    payload = {
        "mode": "observe",
        "light_model_id": str(light.id),
        "heavy_model_id": str(heavy.id),
        "classifier_model_id": str(light.id),
        "org_ids": [str(TEST_ORG_ID)],
    }
    missing = await client.put(POLICY, json=payload)
    assert missing.status_code == 409 and missing.json()["error"]["code"] == "stale_version"
    headers = {"If-Match": original.headers["ETag"]}
    saved = await client.put(POLICY, json=payload, headers=headers)
    assert saved.status_code == 200, saved.text
    assert saved.headers["ETag"] != original.headers["ETag"]
    assert all(saved.json()[key] == value for key, value in payload.items())
    stale = await client.put(POLICY, json={"mode": "off"}, headers=headers)
    assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
    assert (await client.get(POLICY)).json()["mode"] == "observe"
    company = await db.get_one(Tenant, TEST_TENANT_ID, populate_existing=True)
    stored = (company.settings or {}).get("model_routing")
    assert isinstance(stored, dict)
    assert stored["strong_model_id"] == str(heavy.id)
    assert "heavy_model_id" not in stored
    entries = [e for e in await actions(TEST_TENANT_ID) if e.action == "tenant.catalog_update"]
    assert entries and entries[0].target_type == "tenant"
    off = await client.put(
        POLICY, json={"mode": "off"}, headers={"If-Match": saved.headers["ETag"]}
    )
    assert off.status_code == 200 and off.json()["mode"] == "off"


async def test_legacy_strong_model_field_maps_to_heavy_without_ambiguity(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    model = await platform_model(db)
    headers = {"If-Match": (await client.get(POLICY)).headers["ETag"]}
    payload = {"mode": "on", "strong_model_id": str(model.id)}
    conflict = await client.put(
        POLICY, json={**payload, "heavy_model_id": str(uuid4())}, headers=headers
    )
    assert conflict.status_code == 422
    saved = await client.put(POLICY, json=payload, headers=headers)
    assert saved.status_code == 200 and saved.json()["heavy_model_id"] == str(model.id)


async def test_only_chat_models_offered_to_all_target_organizations_can_be_selected(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    hidden = await platform_model(db, "Hidden", is_visible=False)
    foreign = await company_model(db, await foreign_tenant(db), "Outside")
    vector = await platform_model(db, "Vector", kind="embedding", embedding_dimensions=8)
    retired = await platform_model(db, "Retired", retires_on=datetime.now(UTC).date())
    narrow = await platform_model(db, "Narrow")
    org = await db.get_one(Organization, OTHER_ORG_ID)
    org.settings = {
        "catalog_policy": {"items": [{"type": "model", "id": str(narrow.id), "enabled": False}]}
    }
    await db.commit()
    original = await client.get(POLICY)
    assert original.status_code == 200
    headers = {"If-Match": original.headers["ETag"]}
    for rejected in (hidden, foreign, vector, retired, narrow):
        invalid = {"mode": "on", "light_model_id": str(rejected.id)}
        assert (await client.put(POLICY, json=invalid, headers=headers)).status_code == 422
    for slot in ("heavy_model_id", "classifier_model_id"):
        invalid = {"mode": "observe", slot: str(narrow.id)}
        assert (await client.put(POLICY, json=invalid, headers=headers)).status_code == 422
    choice = {"mode": "on", "light_model_id": str(narrow.id), "org_ids": [str(TEST_ORG_ID)]}
    assert (await client.put(POLICY, json=choice, headers=headers)).status_code == 200
    await set_limit(db, allow_system_models=False)
    view = await client.get(POLICY)
    assert str(narrow.id) not in [m["id"] for m in view.json()["models"]]
    saved = await client.put(POLICY, json=choice, headers={"If-Match": view.headers["ETag"]})
    assert saved.status_code == 422
    off = await client.put(POLICY, json={"mode": "off"}, headers={"If-Match": view.headers["ETag"]})
    assert off.status_code == 200


async def test_empty_summary_does_not_include_private_values(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    response = await client.get(SUMMARY, params={"days": 14})
    assert response.status_code == 200, response.text
    assert response.json()["by_tier"] == []
    assert response.json()["runs"] == 0
    assert response.json()["saved_usd"] == response.json()["classifier_usd"] == 0
    assert (await client.get(SUMMARY, params={"days": 0})).status_code == 422


async def test_summary_defaults_to_fourteen_days_and_omits_replacements_and_unrated_costs(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    agent = await add_agent(db)
    now = datetime.now(UTC)
    conversation = await add_conversation(db, agent, user=MEMBER.id, last_activity=now)
    prices = {"input": "0.01", "output": "0.02", "read": "0", "write": "0"}
    for age, reason, complete in [
        (13, "short_text", True),
        (13, "short_text", False),
        (15, "classifier", True),
        (1, "retired", True),
    ]:
        run = ConversationRun(
            tenant_id=TEST_TENANT_ID,
            org_id=TEST_ORG_ID,
            conversation_id=conversation,
            agent_id=agent.id,
            user_id=MEMBER.id,
            source="chat",
            status="completed",
            created_at=now.replace(tzinfo=None) - timedelta(days=age),
            model_routing={"tier": "light", "reason": reason, "price_delta": prices},
        )
        db.add(run)
        await db.flush()
        db.add(
            ConversationRunMetrics(
                run_id=run.id, usage_complete=complete, prompt_tokens=8, completion_tokens=2
            )
        )
    for age, purpose in [(13, "model_routing"), (15, "model_routing"), (2, "chat")]:
        db.add(
            SpendEvent(
                event_id=uuid4(),
                tenant_id=TEST_TENANT_ID,
                purpose=purpose,
                created_at=now - timedelta(days=age),
                cost_usd=Decimal("0.02"),
            )
        )
    await db.commit()

    view = (await client.get(SUMMARY)).json()
    assert (await client.get(SUMMARY, params={"days": 14})).json() == view
    assert view["runs"] == 2 and view["priced_runs"] == 1
    assert view["by_tier"] == [{"tier": "light", "reason": "short_text", "runs": 2}]
    assert (view["saved_usd"], view["classifier_usd"]) == (0.12, 0.02)
    longer = (await client.get(SUMMARY, params={"days": 365})).json()
    assert longer["runs"] == 3 and longer["priced_runs"] == 2
    assert (longer["saved_usd"], longer["classifier_usd"]) == (0.24, 0.04)
    assert (await client.get(SUMMARY, params={"days": 366})).status_code == 422
