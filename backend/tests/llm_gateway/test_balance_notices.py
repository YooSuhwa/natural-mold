"""A terminal credit failure reaches the key owner without sharing the request."""

from dataclasses import replace
from typing import Any
from uuid import UUID, uuid4

import openai
import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.llm_gateway.contracts import CallSpec
from app.llm_gateway.middleware import invoke_with_fallback
from app.models.credential import Credential
from app.models.organization import TenantRoleGrant
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID
from tests.authz.e01_support import add_credential, seed
from tests.authz.h02_support import PATH, rows
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession
from tests.llm_gateway.fakes import Provider, model, route
from tests.llm_gateway.test_attempts import QUOTA
from tests.llm_gateway.test_run_codes import SPENT

CALLER = CallSpec("chat", TEST_TENANT_ID, TEST_ORG_ID, OTHER_USER_ID)


@pytest.fixture
async def key(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> Credential:
    await seed(db)
    monkeypatch.setattr("app.database.async_session", TestSession)
    return await add_credential(db, definition_key="openai")


async def ask(key: UUID, spec: CallSpec = CALLER, *, backup: UUID | None = None) -> str:
    async def send(candidate: Any) -> str:
        return (await candidate.ainvoke("private question")).text

    primary = model(spec=spec, route_=route(credential_id=key))
    fallbacks = [model(spec=spec, route_=route(credential_id=backup))] if backup else []
    return await invoke_with_fallback(primary, fallbacks, send)


@pytest.mark.parametrize("stream", [False, True])
async def test_only_the_current_owner_sees_the_key_label_once(
    db: AsyncSession,
    client: AsyncClient,
    key: Credential,
    monkeypatch: pytest.MonkeyPatch,
    stream: bool,
) -> None:
    Provider(QUOTA).install(monkeypatch)
    for _ in range(2):
        if stream:
            chat = model(spec=CALLER, route_=route(credential_id=key.id))
            with pytest.raises(openai.RateLimitError):
                await anext(chat.astream("private question"))
        else:
            with pytest.raises(openai.RateLimitError):
                await ask(key.id)
    [notice] = await rows()
    assert notice.user_id == TEST_USER_ID and notice.actor_id is None
    assert notice.kind == "connection.owner_needed" and notice.target_type == "credential_quota"
    assert notice.payload == {"target_name": key.name}
    [visible] = (await client.get(PATH)).json()["items"]
    assert visible["target"]["name"] == key.name and visible["link"] == "/credentials"
    assert "private question" not in str(visible)
    key.user_id = OTHER_USER_ID
    await db.commit()
    [hidden] = (await client.get(PATH)).json()["items"]
    assert hidden["target"] == {
        "type": "credential_quota",
        "name": None,
        "id": None,
        "accessible": False,
    }
    assert not hidden["payload"] and hidden["link"] is None


async def test_a_company_key_notifies_its_current_company_admin(
    db: AsyncSession,
    client: AsyncClient,
    key: Credential,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    key.scope, key.org_id, key.user_id, key.is_system = "tenant", None, None, True
    role = TenantRoleGrant(tenant_id=TEST_TENANT_ID, user_id=TEST_USER_ID, role="admin")
    db.add(role)
    await db.commit()
    Provider(QUOTA).install(monkeypatch)
    with pytest.raises(openai.RateLimitError):
        await ask(key.id)
    [notice] = await rows()
    assert notice.user_id == TEST_USER_ID and notice.org_id is None
    [visible] = (await client.get(PATH)).json()["items"]
    assert visible["link"] == "/settings/company/models?tab=credentials"
    assert visible["target"]["id"] == str(key.id)
    await db.delete(role)
    await db.commit()
    assert not (await client.get(PATH)).json()["items"]


async def test_credit_failure_notifies_only_the_final_unavailable_key(
    db: AsyncSession, key: Credential, monkeypatch: pytest.MonkeyPatch
) -> None:
    backup = await add_credential(db, definition_key="openai", owner=OTHER_USER_ID)
    Provider(QUOTA, "success").install(monkeypatch)
    assert await ask(key.id, backup=backup.id) == "success"
    assert not await rows()
    Provider(QUOTA, QUOTA).install(monkeypatch)
    with pytest.raises(openai.RateLimitError):
        await ask(key.id, backup=backup.id)
    [notice] = await rows()
    assert notice.user_id == OTHER_USER_ID and notice.target_id == backup.id


@pytest.mark.parametrize(
    ("answer", "spec"),
    [
        (429, CALLER),
        (SPENT, CALLER),
        (QUOTA, replace(CALLER, tenant_id=uuid4())),
        (QUOTA, replace(CALLER, org_id=OTHER_ORG_ID)),
    ],
)
async def test_other_scopes_and_non_credit_limits_never_notify(
    answer: Any, spec: CallSpec, key: Credential, monkeypatch: pytest.MonkeyPatch
) -> None:
    Provider(answer).install(monkeypatch)
    with pytest.raises(openai.APIStatusError):
        await ask(key.id, spec)
    assert not await rows()


@pytest.mark.parametrize("condition", ["disabled", "unrelated"])
async def test_unusable_keys_do_not_send_notices(
    db: AsyncSession,
    key: Credential,
    monkeypatch: pytest.MonkeyPatch,
    condition: str,
) -> None:
    if condition == "unrelated":
        key.definition_key = "anthropic"
    else:
        key.status = "disabled"
    await db.commit()
    Provider(QUOTA).install(monkeypatch)
    with pytest.raises(openai.RateLimitError):
        await ask(key.id)
    assert not await rows()


async def test_notice_failure_does_not_replace_the_provider_error_or_resend(
    key: Credential,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def unavailable(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("private connection detail")

    monkeypatch.setattr("app.credentials.balance_notices.notify", unavailable)
    wire = Provider(QUOTA).install(monkeypatch)
    with pytest.raises(openai.RateLimitError):
        await ask(key.id)
    assert len(wire.sent) == 1 and not await rows()
    assert "Could not deliver a model key balance notice" in caplog.text
    assert "private connection detail" not in caplog.text
