"""A date shown in an editor belongs to the credential revision the editor loaded."""

from dataclasses import replace
from uuid import UUID

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.credential_audit_log import CredentialAuditLog
from tests.authz.d04_support import seed_scope
from tests.authz.d05_support import TEST_ORG_ID
from tests.authz.e09_support import MEMBER, TENANT, acting_as, actions, make_admin


@pytest.mark.parametrize(
    "path", ["/api/credentials", "/api/system-credentials", f"{TENANT}/credentials"]
)
async def test_editing_a_credential_requires_its_displayed_version(
    path: str, client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await seed_scope(db)
    await make_admin(db)
    actor = replace(MEMBER, is_super_user=path == "/api/system-credentials")
    with acting_as(test_app, actor, TEST_ORG_ID):
        result = await client.post(
            path,
            json={
                "definition_key": "openai",
                "name": "업무 보고",
                "data": {"api_key": "synthetic-secret-for-editor"},
            },
        )
        assert result.status_code == 201, result.text
        row = result.json()
        target = path + "/" + row["id"]
        assert row["expires_on"] is None
        missing = await client.patch(target, json={"expires_on": "2035-07-04"})
        assert missing.status_code == 409 and missing.json()["error"]["code"] == "stale_version"
        before = result.headers["etag"]
        if not path.startswith(TENANT):
            assert (await client.get(target)).headers["etag"] == before
        malformed = await client.patch(
            target, json={"name": "잘못된 저장"}, headers={"If-Match": "*"}
        )
        assert malformed.status_code == 409
        patch = await client.patch(
            target,
            json={"expires_on": "2035-07-04"},
            headers={"If-Match": '"' + row["updated_at"] + '"'},
        )
        assert patch.status_code == 200, patch.text
        assert patch.json()["expires_on"] == "2035-07-04"
        assert patch.headers["etag"] != before
        stale = await client.patch(
            target,
            json={"name": "이전 화면의 이름", "expires_on": None},
            headers={"If-Match": before},
        )
        assert stale.status_code == 409 and stale.json()["error"]["code"] == "stale_version"
        missing_name = await client.patch(target, json={"name": "버전 없는 변경"})
        assert missing_name.status_code == 409
        current = next(item for item in (await client.get(path)).json() if item["id"] == row["id"])
        assert current["name"] == row["name"]
        assert current["expires_on"] == "2035-07-04"
        assert current["updated_at"] == patch.json()["updated_at"]
        cleared = await client.patch(
            target, json={"expires_on": None}, headers={"If-Match": patch.headers["etag"]}
        )
        assert cleared.status_code == 200, cleared.text
        assert cleared.json()["expires_on"] is None
        assert cleared.headers["etag"] != patch.headers["etag"]
        logs = list(
            await db.scalars(
                select(CredentialAuditLog).where(
                    CredentialAuditLog.credential_id == UUID(row["id"])
                )
            )
        )
        assert any(log.action == "create" and log.actor_user_id == actor.id for log in logs)
        changed = [log for log in logs if log.action == "update"]
        assert all(log.actor_user_id == actor.id for log in changed)
        assert {
            ((log.log_metadata or {})["expires_on_before"], (log.log_metadata or {})["expires_on"])
            for log in changed
        } == {(None, "2035-07-04"), ("2035-07-04", None)}
        assert all("synthetic-secret-for-editor" not in str(log.log_metadata) for log in logs)
        events = await actions(row["id"])
        action = "tenant.credential_update" if path.startswith(TENANT) else "credential.update"
        edits = [item for item in events if item.action == action]
        assert all(item.actor_user_id == actor.id for item in edits)
        assert {
            (
                (item.event_metadata or {})["expires_on_before"],
                (item.event_metadata or {})["expires_on"],
            )
            for item in edits
        } == {(None, "2035-07-04"), ("2035-07-04", None)}
        assert all("synthetic-secret-for-editor" not in str(item.event_metadata) for item in events)


@pytest.mark.parametrize(
    "path", ["/api/credentials", "/api/system-credentials", f"{TENANT}/credentials"]
)
async def test_impossible_expiry_preserves_the_saved_day_and_edit_version(
    path: str, client: AsyncClient, db: AsyncSession, test_app: FastAPI
) -> None:
    await seed_scope(db)
    await make_admin(db)
    actor = replace(MEMBER, is_super_user=path == "/api/system-credentials")
    payload = {
        "definition_key": "openai",
        "name": "윤일 보고",
        "data": {"api_key": "leap-date-fixture"},
    }
    impossible = {"expires_on": "2035-02-29"}
    with acting_as(test_app, actor, TEST_ORG_ID):
        refused = await client.post(path, json={**payload, **impossible})
        assert refused.status_code == 422, refused.text
        assert any(
            item["loc"] == ["body", "expires_on"] for item in refused.json()["error"]["details"]
        )
        assert "leap-date-fixture" not in refused.text
        assert not any(item["name"] == payload["name"] for item in (await client.get(path)).json())

        created = await client.post(path, json={**payload, "expires_on": "2036-02-29"})
        assert created.status_code == 201, created.text
        row = created.json()
        assert row["expires_on"] == "2036-02-29"
        target = f"{path}/{row['id']}"
        version = {"If-Match": created.headers["etag"]}
        refused = await client.patch(
            target, json={"name": "변경 시도", **impossible}, headers=version
        )
        assert refused.status_code == 422, refused.text
        assert any(
            item["loc"] == ["body", "expires_on"] for item in refused.json()["error"]["details"]
        )
        current = next(item for item in (await client.get(path)).json() if item["id"] == row["id"])
        assert current["name"] == payload["name"]
        assert current["expires_on"] == row["expires_on"]
        assert current["updated_at"] == row["updated_at"]

        fixed = await client.patch(target, json={"expires_on": "2036-03-01"}, headers=version)
        assert fixed.status_code == 200, fixed.text
        assert fixed.json()["expires_on"] == "2036-03-01"
        assert fixed.headers["etag"] != created.headers["etag"]
