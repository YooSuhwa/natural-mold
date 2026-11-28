"""E-09: ``GET|PUT /api/tenants/{tenant_id}/policies`` (plan 9.7, S05)."""

from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from tests.authz.d04_support import seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e09_support import MEMBER, TENANT, acting_as, actions, make_admin
from tests.authz.unit_scope_fixture import TEST_TENANT_ID

POLICIES = f"{TENANT}/policies"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, test_app: FastAPI):
    await seed_scope(db)
    with acting_as(test_app, MEMBER, TEST_ORG_ID):
        yield


async def test_member_reads_the_default_approval_policy(client: AsyncClient) -> None:
    response = await client.get(POLICIES)
    assert response.status_code == 200, response.text
    assert response.json()["marketplace_tenant_publish"] == "approval"
    assert response.headers["ETag"]


async def test_foreign_company_is_404(client: AsyncClient) -> None:
    response = await client.get(f"/api/tenants/{uuid4()}/policies")
    assert response.status_code == 404


async def test_member_cannot_update(client: AsyncClient) -> None:
    etag = (await client.get(POLICIES)).headers["ETag"]
    response = await client.put(
        POLICIES, json={"marketplace_tenant_publish": "open"}, headers={"If-Match": etag}
    )
    assert response.status_code == 403
    assert response.json()["error"]["code"] == "permission_required"


async def test_admin_updates_with_audit_and_version(client: AsyncClient, db: AsyncSession) -> None:
    await make_admin(db)
    etag = (await client.get(POLICIES)).headers["ETag"]
    stale = await client.put(
        POLICIES, json={"marketplace_tenant_publish": "open"}, headers={"If-Match": '"x"'}
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "stale_version"
    response = await client.put(
        POLICIES, json={"marketplace_tenant_publish": "disabled"}, headers={"If-Match": etag}
    )
    assert response.status_code == 200, response.text
    assert response.json()["marketplace_tenant_publish"] == "disabled"
    assert response.headers["ETag"] != etag
    assert (await client.get(POLICIES)).json()["marketplace_tenant_publish"] == "disabled"
    events = [e for e in await actions(TEST_TENANT_ID) if e.action.startswith("policy.")]
    assert [e.action for e in events] == ["policy.marketplace_publish_update"]
    assert events[0].event_metadata is not None
    assert (events[0].event_metadata["before"], events[0].event_metadata["after"]) == (
        "approval",
        "disabled",
    )


async def test_invalid_value_is_422(client: AsyncClient, db: AsyncSession) -> None:
    await make_admin(db)
    etag = (await client.get(POLICIES)).headers["ETag"]
    response = await client.put(
        POLICIES, json={"marketplace_tenant_publish": "anyone"}, headers={"If-Match": etag}
    )
    assert response.status_code == 422


@pytest.mark.parametrize("form", ["body", "weak"])
async def test_admin_echoes_the_json_version_as_if_match(
    client: AsyncClient, db: AsyncSession, form: str
) -> None:
    await make_admin(db)
    body_version = (await client.get(POLICIES)).json()["updated_at"]
    assert body_version.endswith("Z")
    header = f'"{body_version}"' if form == "body" else f'W/"{body_version}"'
    response = await client.put(
        POLICIES, json={"marketplace_tenant_publish": "disabled"}, headers={"If-Match": header}
    )
    assert response.status_code == 200, response.text


# --- whether a request a model provider refused may be resent --------------------------


async def _put_policies(client: AsyncClient, body: dict[str, object]):
    etag = (await client.get(POLICIES)).headers["ETag"]
    return await client.put(
        POLICIES,
        json={"marketplace_tenant_publish": "approval", **body},
        headers={"If-Match": etag},
    )


async def test_a_refused_request_is_not_resent_by_default(client: AsyncClient) -> None:
    body = (await client.get(POLICIES)).json()

    assert body["model_refusal_retry"] == {"mode": "off", "providers": []}


async def test_an_admin_allows_a_resend_within_the_same_provider(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)

    response = await _put_policies(client, {"model_refusal_retry": {"mode": "same_provider"}})

    assert response.status_code == 200, response.text
    assert response.json()["model_refusal_retry"] == {"mode": "same_provider", "providers": []}
    events = [e for e in await actions(TEST_TENANT_ID) if e.action.startswith("policy.")]
    assert [e.action for e in events] == ["policy.model_refusal_retry_update"]
    assert events[0].event_metadata is not None
    assert events[0].event_metadata["before"] == {"mode": "off", "providers": []}
    assert events[0].event_metadata["after"] == {"mode": "same_provider", "providers": []}


async def test_an_allowed_provider_must_be_one_the_company_uses(
    client: AsyncClient, db: AsyncSession
) -> None:
    from app.models.model import Model

    await make_admin(db)
    db.add(Model(provider="openai", model_name="gpt-4o", display_name="GPT-4o"))
    await db.commit()

    unknown = await _put_policies(
        client, {"model_refusal_retry": {"mode": "allowed_providers", "providers": ["acme"]}}
    )
    empty = await _put_policies(client, {"model_refusal_retry": {"mode": "allowed_providers"}})
    allowed = await _put_policies(
        client, {"model_refusal_retry": {"mode": "allowed_providers", "providers": ["openai"]}}
    )

    assert unknown.status_code == 422
    assert unknown.json()["error"]["code"] == "MODEL_REFUSAL_RETRY_PROVIDER_UNKNOWN"
    assert empty.status_code == 422
    assert empty.json()["error"]["code"] == "MODEL_REFUSAL_RETRY_PROVIDERS_REQUIRED"
    assert allowed.status_code == 200, allowed.text
    assert allowed.json()["model_refusal_retry"] == {
        "mode": "allowed_providers",
        "providers": ["openai"],
    }


async def test_an_update_that_omits_the_resend_policy_keeps_it(
    client: AsyncClient, db: AsyncSession
) -> None:
    await make_admin(db)
    await _put_policies(client, {"model_refusal_retry": {"mode": "same_provider"}})

    response = await _put_policies(client, {"marketplace_tenant_publish": "disabled"})

    assert response.status_code == 200, response.text
    assert response.json()["model_refusal_retry"]["mode"] == "same_provider"


def test_the_stored_resend_policy_is_read_for_a_run() -> None:
    from app.agent_runtime.runtime.model_refusal import RefusalRetry, retry_from_settings

    assert retry_from_settings(None) == RefusalRetry()
    assert retry_from_settings({"model_refusal_retry": {"mode": "bogus"}}) == RefusalRetry()
    assert retry_from_settings(
        {"model_refusal_retry": {"mode": "allowed_providers", "providers": ["openai", 3]}}
    ) == RefusalRetry("allowed_providers", frozenset({"openai"}))
