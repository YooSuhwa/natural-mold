"""D-04 credential, model and health routes: shadow samples and enforce decisions (9.5)."""

from uuid import UUID

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.denials import org_access_denied
from app.authz.service_types import Verdict
from app.credentials import mutation_scope, service, tester
from app.credentials.creation import CredentialCreation
from app.credentials.personal import is_personal_definition
from app.models.credential import Credential
from app.models.model import Model
from app.outbound.client import outbound_http_client
from tests.authz.d04_support import (
    OTHER_USER_ID,
    AuthzSwitch,
    allow,
    authz,
    grant_to_me,
    seed_scope,
)
from tests.authz.unit_scope_fixture import create_test_credential, unit_context
from tests.conftest import TEST_USER_ID, TestSession

__all__ = ["authz"]


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed_scope(db)


async def _credential(db: AsyncSession, owner=TEST_USER_ID):
    creation = CredentialCreation(definition_key="http_bearer", name="c", data={"token": "x"})
    credential = await create_test_credential(db, creation, unit_context(owner))
    await db.commit()
    return credential


async def _model(db: AsyncSession, name: str = "m") -> Model:
    model = Model(provider="openai", model_name=name, display_name=name, is_visible=True)
    db.add(model)
    await db.commit()
    return model


async def test_shadow_credential_detail_samples_and_keeps_legacy_404(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    other = await _credential(db, OTHER_USER_ID)
    authz.use(mode="shadow")
    response = await client.get(f"/api/credentials/{other.id}")
    assert (response.status_code, response.json()["error"]["code"]) == (
        404,
        "CREDENTIAL_NOT_FOUND",
    )
    assert [(s.obj, s.legacy) for s in authz.samples] == [
        (f"credential:{other.id}", Verdict.NOT_FOUND)
    ]


async def test_enforce_credential_grantee_reads_metadata_but_cannot_edit(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    other = await _credential(db, OTHER_USER_ID)
    await grant_to_me(db, "credential", other.id)
    authz.use(allow(("can_use", f"credential:{other.id}")))
    assert (await client.get(f"/api/credentials/{other.id}")).status_code == 200
    assert [row["id"] for row in (await client.get("/api/credentials")).json()] == [str(other.id)]
    edit = await client.patch(f"/api/credentials/{other.id}", json={"name": "n"})
    assert edit.status_code == 403
    assert edit.json()["error"]["details"]["required"] == "can_edit"


async def test_enforce_credential_grantee_cannot_read_the_audit_log(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    other = await _credential(db, OTHER_USER_ID)
    await grant_to_me(db, "credential", other.id)
    authz.use(allow(("can_use", f"credential:{other.id}")))
    denied = await client.get(f"/api/credentials/{other.id}/audit-logs")
    assert denied.status_code == 403
    assert denied.json()["error"]["details"]["required"] == "can_edit"


async def test_enforce_credential_without_tuple_is_the_existing_404(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    mine = await _credential(db)
    authz.use()
    response = await client.get(f"/api/credentials/{mine.id}")
    assert response.json()["error"]["code"] == "CREDENTIAL_NOT_FOUND"
    assert (await client.get("/api/credentials")).json() == []


ENDPOINT = {
    "base_url": "https://owner.example/v1",
    "api_key": "owner-secret",
    "image_model": "draw-1",
}


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str | None]]:
    """The address and key of every request a connection test sends; nothing leaves the process."""
    requests: list[tuple[str, str | None]] = []

    def answer(request: httpx.Request) -> httpx.Response:
        requests.append((str(request.url), request.headers.get("authorization")))
        return httpx.Response(200, json={"data": []})

    monkeypatch.setattr(
        tester,
        "outbound_http_client",
        lambda **options: outbound_http_client(**options, transport=httpx.MockTransport(answer)),
    )
    return requests


async def _managed(
    db: AsyncSession,
    authz: AuthzSwitch,
    definition_key: str = "openai_compatible",
    data: dict | None = None,
    owner=OTHER_USER_ID,
) -> str:
    """A credential the caller manages; by default another member owns it."""
    creation = CredentialCreation(definition_key, "c", data or ENDPOINT)
    row = await create_test_credential(db, creation, unit_context(owner))
    await db.commit()
    await grant_to_me(db, "credential", row.id)
    held = f"credential:{row.id}"
    authz.use(allow(("can_use", held), ("can_edit", held), ("can_delete", held)))
    return f"/api/credentials/{row.id}"


async def _version(client: AsyncClient, path: str) -> dict[str, str]:
    response = await client.get(path)
    assert response.status_code == 200, response.text
    return {"If-Match": response.headers["etag"]}


async def _stored(path: str) -> tuple[Credential, dict]:
    async with TestSession() as db:
        row = await db.get_one(Credential, UUID(path.rsplit("/", 1)[1]))
        return row, await service.decrypt_with_external(row)


async def test_enforce_credential_manager_reads_edits_tests_and_deletes(
    client: AsyncClient, db, authz: AuthzSwitch, sent
) -> None:
    path = await _managed(db, authz)
    edit = {"name": "renamed", "status": "disabled", "is_shared": False}
    answers = [
        await client.get(path),
        await client.patch(path, headers=await _version(client, path), json=edit),
        await client.post(f"{path}/test"),
        await client.get(f"{path}/audit-logs"),
        await client.delete(path),
    ]
    assert [answer.status_code for answer in answers] == [200, 200, 200, 200, 204]
    assert not any("owner-secret" in answer.text for answer in answers)
    assert (answers[1].json()["name"], answers[1].json()["status"]) == ("renamed", "disabled")
    assert answers[2].json()["success"] is True
    assert sent == [("https://owner.example/v1/models", "Bearer owner-secret")]
    logs = [(log["action"], log["actor_user_id"]) for log in answers[3].json()]
    assert sorted(logs) == [
        ("create", str(OTHER_USER_ID)),
        ("test", str(TEST_USER_ID)),
        ("update", str(TEST_USER_ID)),
    ]


@pytest.mark.parametrize("merge", [True, False])
async def test_credential_manager_cannot_keep_a_secret_while_changing_values(
    client: AsyncClient, db, authz: AuthzSwitch, sent, merge: bool
) -> None:
    path = await _managed(db, authz)
    address = {"base_url": "https://manager.example/v1"}
    refused = await client.patch(
        path, headers=await _version(client, path), json={"data": address, "merge_data": merge}
    )
    assert refused.status_code == 422
    assert refused.json()["error"]["code"] == "CREDENTIAL_SECRETS_REQUIRED"
    assert refused.json()["error"]["details"] == {"fields": ["api_key"]}
    assert (await _stored(path))[1] == ENDPOINT
    await client.post(f"{path}/test")
    assert sent == [("https://owner.example/v1/models", "Bearer owner-secret")]

    replaced = {**address, "api_key": "manager-secret"}
    changed = await client.patch(
        path, headers=await _version(client, path), json={"data": replaced, "merge_data": merge}
    )
    assert changed.status_code == 200
    assert (await _stored(path))[1] == ({**ENDPOINT, **replaced} if merge else replaced)


async def test_credential_owner_still_changes_only_the_address(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    path = await _managed(db, authz, owner=TEST_USER_ID)
    address = {"base_url": "https://moved.example/v1"}
    changed = await client.patch(
        path, headers=await _version(client, path), json={"data": address, "merge_data": True}
    )
    assert changed.status_code == 200
    assert (await _stored(path))[1] == {**ENDPOINT, **address}


async def test_a_field_the_definition_does_not_declare_counts_as_a_secret(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    path = await _managed(db, authz, data={**ENDPOINT, "extra_header": "x"})
    data = {"base_url": "https://manager.example/v1", "api_key": "manager-secret"}
    refused = await client.patch(
        path, headers=await _version(client, path), json={"data": data, "merge_data": True}
    )
    assert refused.status_code == 422
    assert "extra_header" in refused.json()["error"]["message"]
    assert refused.json()["error"]["details"] == {"fields": ["extra_header"]}


async def test_changing_values_leaves_a_disabled_credential_disabled(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    path = await _managed(db, authz)
    await client.patch(path, headers=await _version(client, path), json={"status": "disabled"})
    data = {"api_key": "manager-secret"}
    changed = await client.patch(
        path, headers=await _version(client, path), json={"data": data, "merge_data": True}
    )
    assert (changed.status_code, changed.json()["status"]) == (200, "disabled")
    assert (await _stored(path))[1] == {**ENDPOINT, **data}


async def test_credential_manager_cannot_change_sharing(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    path = await _managed(db, authz)
    denied = await client.patch(
        path, headers=await _version(client, path), json={"name": "renamed", "is_shared": True}
    )
    assert denied.status_code == 403
    assert denied.json()["error"]["details"]["required"] == "can_share"
    row, _ = await _stored(path)
    assert (row.name, row.is_shared) == ("c", False)


async def test_only_the_credential_owner_sees_what_a_test_sent_and_received(
    client: AsyncClient, db, authz: AuthzSwitch, sent
) -> None:
    """The key stays out of the address, and only the owner sees the details."""
    google = {"api_key": "owner-secret"}
    path = await _managed(db, authz, "google_genai", google)
    tested = await client.post(f"{path}/test")
    assert "owner-secret" not in sent[0][0]
    assert (tested.json()["success"], tested.json()["message"]) == (True, "HTTP 200")
    row, _ = await _stored(path)
    assert row.last_test_result and row.last_test_result["success"] is True
    shown = [
        tested,
        await client.get(path),
        await client.get("/api/credentials"),
        await client.patch(path, headers=await _version(client, path), json={"name": "renamed"}),
    ]
    assert not any("owner-secret" in answer.text for answer in shown)
    assert shown[1].json()["last_test_result"] == {
        "success": True,
        "http_status": 200,
        "message": "HTTP 200",
    }

    mine = await _managed(db, authz, "google_genai", google, owner=TEST_USER_ID)
    assert (await client.post(f"{mine}/test")).json()["details"]["status_code"] == 200
    assert (await client.get(mine)).json()["last_test_result"]["details"]["status_code"] == 200


@pytest.mark.parametrize("owner", [OTHER_USER_ID, TEST_USER_ID], ids=["manager", "owner"])
async def test_only_the_credential_owner_reads_raw_errors_in_the_audit_log(
    client: AsyncClient, db, authz: AuthzSwitch, owner
) -> None:
    """A failed call's text can hold what another person sent. The address's query is not
    stored at all: it can hold the key and what that person searched for."""
    path = await _managed(db, authz, owner=owner)
    error = "Client error for url 'https://api.example/search?q=salary&key=owner-secret'"
    await service.write_audit_log(
        db,
        credential_id=(await _stored(path))[0].id,
        actor_user_id=OTHER_USER_ID,
        action="invoke",
        ip="10.0.0.7",
        user_agent="Browser",
        error=error,
        metadata={"meta_url": "https://mcp.example/?token=someone"},
    )
    await db.commit()
    logs = {log["action"]: log for log in (await client.get(f"{path}/audit-logs")).json()}
    failed = logs["invoke"]
    assert (failed["ip"], failed["user_agent"]) == ("10.0.0.7", "Browser")
    assert failed["actor_user_id"] == str(OTHER_USER_ID)
    if owner == TEST_USER_ID:
        assert failed["error"] == "Client error for url 'https://api.example/search'"
        assert failed["log_metadata"] == {"meta_url": "https://mcp.example/?token=someone"}
    else:
        assert (failed["error"], failed["log_metadata"]) == ("<redacted>", None)
        assert logs["create"]["error"] is None


@pytest.mark.parametrize("definition_key", sorted(service.OAUTH_DEFINITIONS))
async def test_a_leftover_share_does_not_manage_a_personal_account(
    client: AsyncClient, db, authz: AuthzSwitch, definition_key: str
) -> None:
    """Shares made before personal accounts became unshareable (E-05) are not revoked."""
    assert is_personal_definition(definition_key)
    account = {"client_id": "owner-client", "client_secret": "owner-secret"}
    path = await _managed(db, authz, definition_key, account)
    replaced = {"client_id": "owner-client", "client_secret": "manager-secret"}
    for denied in (
        await client.patch(path, headers=await _version(client, path), json={"data": replaced}),
        await client.patch(path, headers=await _version(client, path), json={"name": "renamed"}),
        await client.post(f"{path}/test"),
        await client.get(f"{path}/audit-logs"),
    ):
        assert denied.status_code == 403
        assert denied.json()["error"]["details"]["required"] == "can_edit"
    reconnected = await client.post(f"/api/oauth2-credential/auth/{path.rsplit('/', 1)[1]}")
    assert reconnected.status_code == 404
    row, data = await _stored(path)
    assert (row.name, data) == ("c", account)


async def test_credential_test_checks_the_editor_before_sending_the_key(
    client: AsyncClient, db, authz: AuthzSwitch, sent, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = await _managed(db, authz)

    async def left(*_args: object) -> None:
        raise org_access_denied()

    monkeypatch.setattr(mutation_scope, "resolve_private_actor", left)
    denied = await client.post(f"{path}/test")
    assert denied.status_code == 403
    assert sent == []
    assert (await _stored(path))[0].last_tested_at is None


async def test_enforce_model_catalog_returns_only_allowed_models(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    allowed, hidden = await _model(db, "allowed"), await _model(db, "hidden")
    authz.use(allow(("can_use", f"llm_model:{allowed.id}")))
    assert [row["id"] for row in (await client.get("/api/models")).json()] == [str(allowed.id)]
    assert (await client.get(f"/api/models/{allowed.id}")).status_code == 200
    missing = await client.get(f"/api/models/{hidden.id}")
    assert (missing.status_code, missing.json()["error"]["code"]) == (404, "MODEL_NOT_FOUND")
    health = await client.get("/api/health/models")
    assert [row["target_id"] for row in health.json()] == [str(allowed.id)]


async def test_legacy_model_routes_resolve_no_organization(client: AsyncClient, db) -> None:
    model = await _model(db)
    assert (await client.get(f"/api/models/{model.id}")).status_code == 200
    ids = {row["id"] for row in (await client.get("/api/models")).json()}
    assert str(model.id) in ids


async def test_health_history_checks_the_target_when_enforced(
    client: AsyncClient, db, authz: AuthzSwitch
) -> None:
    model = await _model(db)
    query = {"target_kind": "model", "target_id": str(model.id)}
    assert (await client.get("/api/health/history", params=query)).json() == []
    authz.use()
    denied = await client.get("/api/health/history", params=query)
    assert (denied.status_code, denied.json()["error"]["code"]) == (404, "MODEL_NOT_FOUND")
    authz.use(mode="shadow")
    assert (await client.get("/api/health/history", params=query)).status_code == 200
    assert authz.samples[-1].legacy is Verdict.ALLOW
