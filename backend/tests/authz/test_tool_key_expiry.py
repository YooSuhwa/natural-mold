from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.credentials import connection_requirements, tenant_encryption
from app.credentials.run_resolution import (
    connections_collected,
    credentials_as_stored,
    credentials_unrefreshed,
)
from app.exceptions import AppError
from app.mcp.auth import resolve_mcp_auth
from app.models.credential import Credential
from app.tools.domain import ToolRunContext
from app.tools.registry import registry
from tests.authz.d04_support import add_tool
from tests.authz.e01_support import seed
from tests.authz.f05_support import (
    CALLER,
    OWNER,
    bind,
    enforce,
    per_user_server,
    per_user_tool,
    require_links,
    run_config,
    secret,
    shared_agent,
)


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


@pytest.mark.parametrize("mode", ["shared", "per_user"])
async def test_tool_trial_rejects_an_expired_key_until_renewed(
    db: AsyncSession, client: AsyncClient, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    tool = await add_tool(db, owner=CALLER)
    tool.parameters = {"method": "GET", "url": "https://inventory.example.test/count"}
    tool.credential_mode, tool.credential_definition_key = mode, "http_api_key"
    saved = await secret(db, CALLER, "initial-fixture", "http_api_key")
    if mode == "shared":
        tool.credential_id = saved.id
    else:
        await bind(db, CALLER, "tool", tool.id, saved)
    await db.commit()
    trial = f"/api/tools/{tool.id}/run"
    path = f"/api/credentials/{saved.id}"
    sent: list[str | None] = []

    async def invoke(ctx: ToolRunContext) -> dict[str, Any]:
        sent.append((ctx.credentials or {}).get("api_key"))
        return {"http_status": 200, "body": "ok"}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    version = (await client.get(path)).headers["etag"]
    expired = await client.patch(
        path,
        json={"expires_on": (datetime.now(UTC).date() - timedelta(days=1)).isoformat()},
        headers={"If-Match": version},
    )
    assert expired.status_code == 200, expired.text
    denied = await client.post(trial)
    assert not sent
    assert denied.status_code == 403 and denied.json()["error"]["code"] == "credential_expired"
    await db.refresh(tool)
    assert tool.last_used_at is None

    renewed = await client.patch(
        path,
        json={
            "expires_on": None,
            "data": {"header_name": "X-Fixture", "api_key": "renewed-fixture"},
        },
        headers={"If-Match": expired.headers["etag"]},
    )
    assert renewed.status_code == 200, renewed.text
    accepted = await client.post(trial)
    assert accepted.status_code == 200 and accepted.json()["success"] is True, accepted.text
    assert sent and set(sent) == {"renewed-fixture"}
    await db.refresh(tool)
    assert tool.last_used_at is not None


@pytest.mark.parametrize("kind", ["tool", "mcp_server"])
async def test_expired_run_connection_is_available_only_for_masking(
    db: AsyncSession, kind: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await shared_agent(db)
    factory = per_user_tool if kind == "tool" else per_user_server
    row = await factory(db, agent)
    await require_links(db, agent)
    saved = await secret(db, CALLER, "masked-fixture")
    saved.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    await bind(db, CALLER, kind, row.id, saved)
    user = f"user:{CALLER}"
    authz = enforce((user, "can_run", f"agent:{agent.id}"), (user, "can_use", f"{kind}:{row.id}"))

    [masked] = await run_config(db, agent, authz, read_only=True)
    assert masked["credentials"]["token"] == "masked-fixture"
    with pytest.raises(AppError) as expired:
        await run_config(db, agent, authz)
    assert expired.value.code == "credential_expired"
    pending: list[dict[str, Any]] = []
    with connections_collected(pending):
        waiting = await run_config(db, agent, authz)
    assert not any(tool.get("credential_id") == str(saved.id) for tool in waiting)
    requirement = next(item for item in pending if item["resource"]["id"] == str(row.id))
    assert requirement["reason"] == "expired" and requirement["required"]

    with monkeypatch.context() as off:
        off.setattr(connection_requirements.settings, "tool_connection_card_enabled", False)
        with pytest.raises(AppError) as refused:
            await run_config(db, agent, authz)
        assert refused.value.code == "credential_expired"

    for recovery in (credentials_as_stored, credentials_unrefreshed):
        with recovery(), pytest.raises(AppError) as resumed:
            await run_config(db, agent, authz)
        assert resumed.value.code == "credential_expired"
    saved.expires_on = None
    await db.commit()
    [ready] = await run_config(db, agent, authz)
    assert ready["credential_id"] == str(saved.id)


@pytest.mark.parametrize(
    ("contract", "mode", "usable"),
    [
        ("enforce", "shared", True),
        ("enforce", "per_user", True),
        ("enforce", "lent", False),
        ("off", "shared", True),
        ("off", "per_user", True),
        ("off", "lent", True),
    ],
)
async def test_a_key_that_expires_during_a_run_is_not_sent_again(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, contract: str, mode: str, usable: bool
) -> None:
    from app.agent_runtime.tool_factory import create_tool_for_runtime
    from app.config import settings
    from app.credentials import boundary
    from app.models import ConversationRun
    from app.tool_gateway import dispatch
    from tests.authz.g03_support import seed_conversation
    from tests.tool_gateway.dispatch_policy import allow_registered_call

    monkeypatch.setattr(settings, "execution_contract_mode", contract)
    agent = await shared_agent(db)
    tool = await per_user_tool(db, agent)
    await require_links(db, agent)
    tool.parameters = {"method": "GET", "url": "https://inventory.example.test/count"}
    tool.risk_tier = 1
    saved = await secret(db, CALLER if mode == "per_user" else OWNER, "day-fixture")
    saved.expires_on = datetime.now(UTC).date() + timedelta(days=1)
    if mode == "shared":
        tool.credential_mode, tool.credential_id, tool.user_id = mode, saved.id, OWNER
    else:
        await bind(db, CALLER, "tool", tool.id, saved)
    user = f"user:{CALLER}"
    authz = enforce(
        (user, "can_run", f"agent:{agent.id}"),
        (user, "can_use", f"tool:{tool.id}"),
        (user, "can_use", f"credential:{saved.id}"),
    )
    sent: list[str | None] = []

    async def invoke(ctx: ToolRunContext) -> dict[str, Any]:
        sent.append((ctx.credentials or {}).get("token"))
        return {"http_status": 200, "body": "ok"}

    monkeypatch.setattr(registry.require(tool.definition_key), "runner", invoke)
    await allow_registered_call(db, tool)
    run = ConversationRun(
        conversation_id=(await seed_conversation(db)).id,
        agent_id=agent.id,
        user_id=CALLER,
        org_id=agent.org_id,
        tenant_id=agent.tenant_id,
        source="chat",
        run_source="CHAT",
        status="running",
        owner_generation=1,
        is_active=True,
    )
    db.add(run)
    await db.commit()
    [config] = await run_config(db, agent, authz)
    runtime = create_tool_for_runtime({**config, "run_id": str(run.id)})
    assert runtime is not None

    async def call(number: int) -> None:
        await runtime.ainvoke(
            {"name": runtime.name, "args": {}, "id": f"call-{number}", "type": "tool_call"},
            config={"configurable": {"moldy_run_id": str(run.id)}},
        )

    asked: list[str | None] = []
    monkeypatch.setattr(dispatch, "reask", lambda _call, decision: asked.append(decision.reask))
    await call(1)
    first = ["day-fixture"] if usable else []
    assert sent == first and bool(asked) is not usable

    asked.clear()
    later = SimpleNamespace(now=lambda zone: datetime.now(zone) + timedelta(days=2))
    monkeypatch.setattr(boundary, "datetime", later)
    await call(2)
    assert sent == first and asked == ["account_changed"]
    with pytest.raises(AppError) as resumed:
        await run_config(db, agent, authz)
    assert resumed.value.code == "credential_expired"


async def test_mcp_manual_key_is_not_an_oauth_refresh(db: AsyncSession) -> None:
    saved = await secret(db, CALLER, "manual-fixture")
    saved.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    await db.commit()
    with pytest.raises(AppError) as denied:
        await resolve_mcp_auth(db, credential_id=saved.id, user_id=CALLER)
    assert denied.value.code == "credential_expired"
    saved.expires_on = None
    await db.commit()
    recovered = await resolve_mcp_auth(db, credential_id=saved.id, user_id=CALLER)
    assert recovered.headers["Authorization"] == "Bearer manual-fixture"


@pytest.mark.parametrize("kind", ["tool", "mcp_server"])
@pytest.mark.parametrize("company", [False, True], ids=["personal", "company"])
async def test_expired_optional_tool_leaves_other_tools_available(
    db: AsyncSession, kind: str, company: bool
) -> None:
    from app.services import chat_service
    from tests.authz.f05_support import identity, loaded
    from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context

    agent = await shared_agent(db)
    factory = per_user_tool if kind == "tool" else per_user_server
    row = await factory(db, agent)
    other = await per_user_tool(db, agent)
    if company:
        saved = Credential(
            id=uuid4(),
            scope="tenant",
            tenant_id=TEST_TENANT_ID,
            definition_key="http_bearer",
            name="공용 재고 조회",
            is_system=True,
            status="active",
        )
        await tenant_encryption.seal(saved, {"token": "company-fixture"}, db=db)
        db.add(saved)
        row.credential_mode, row.credential_id = "shared", saved.id
    else:
        saved = await secret(db, CALLER, "expired-fixture")
        await bind(db, CALLER, kind, row.id, saved)
    saved.expires_on = datetime.now(UTC).date() - timedelta(days=1)
    await bind(db, CALLER, "tool", other.id, await secret(db, CALLER, "current-fixture"))
    user = f"user:{CALLER}"
    authz = enforce(
        (user, "can_run", f"agent:{agent.id}"),
        (user, "can_use", f"{kind}:{row.id}"),
        (user, "can_use", f"tool:{other.id}"),
        (user, "can_use", f"credential:{saved.id}"),
    )
    skipped: list[dict[str, Any]] = []
    configured = await chat_service.build_tools_config(
        await loaded(db, agent),
        context=unit_context(CALLER),
        db=db,
        identity=identity(agent),
        authz=authz,
        skipped=skipped,
    )
    assert any(item.get("tool_id") == str(other.id) for item in configured)
    assert not any(item.get("credential_id") == str(saved.id) for item in configured)
    missing = next(item for item in skipped if item["resource"]["id"] == str(row.id))
    assert not missing["required"]
    if company:
        assert missing["reason"] == "owner_repair"
        assert missing["connect"]["kind"] == "none"
        public = connection_requirements.to_public(
            missing, viewer_user_id=CALLER, can_view_config=False
        )
        assert public["connect"]["credential_id"] is None
    else:
        assert missing["reason"] == "expired"

    await tenant_encryption.seal(saved, {"token": "renewed-fixture"}, db=db)
    saved.expires_on = None
    await db.commit()
    restored = await run_config(db, agent, authz)
    ready = next(item for item in restored if item.get("credential_id") == str(saved.id))
    assert ready["credentials"]["token"] == "renewed-fixture"
    assert any(item.get("tool_id") == str(other.id) for item in restored)
