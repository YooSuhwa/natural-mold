"""The worker and the local authorization service share a recorded, single-use send."""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace
from uuid import UUID

import httpx
import jwt
import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, settings
from app.llm_authz import server, tokens
from app.llm_authz.contract import GATEWAY, KEY, MODEL, PATH, REASON, VERDICT, Refusal
from app.llm_gateway.contracts import CallSpec, LogicalCall, Route, RouteCall, Ticket
from app.llm_gateway.ledger import PostgresLedger
from app.llm_gateway.transports import through_agentgateway
from app.models.agent import Agent
from app.models.conversation_run import ConversationRun
from app.models.execution_contract import Attempt
from app.models.model import Model
from app.models.organization import Tenant
from tests.authz.e07_support import credential, foreign_tenant, set_limit
from tests.authz.g03_support import seed_conversation
from tests.authz.unit_scope_fixture import TEST_ORG_ID, TEST_TENANT_ID
from tests.conftest import TEST_USER_ID, TestSession

SAMPLE = "synthetic-provider-value"


def test_local_calls_default_to_direct_transport(monkeypatch: pytest.MonkeyPatch) -> None:
    default = Settings.model_fields["llm_gateway_transport"].default
    assert default == "direct"
    monkeypatch.setattr(settings, "llm_gateway_transport", default)
    assert not through_agentgateway(Route("openai", "gpt-4o", ""))


@pytest.fixture
async def running(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> ConversationRun:
    monkeypatch.setattr(settings, "llm_authz_token_secret", "t" * 32)
    monkeypatch.setattr(settings, "llm_authz_gateway_secret", "g" * 32)
    chat = await seed_conversation(db)
    run = ConversationRun(
        conversation_id=chat.id,
        agent_id=chat.agent_id,
        user_id=TEST_USER_ID,
        tenant_id=TEST_TENANT_ID,
        org_id=TEST_ORG_ID,
        source="chat",
        status="running",
        is_active=True,
    )
    db.add(run)
    await db.commit()
    return run


async def _record(
    db: AsyncSession, run: ConversationRun, *, owner: UUID | None = TEST_TENANT_ID
) -> tuple[RouteCall, Ticket]:
    key = await credential(db, tenant_id=owner, key=SAMPLE)
    assert key.data_encrypted and SAMPLE not in key.data_encrypted
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    if owner == tenant.id:
        tenant.settings = {
            **(tenant.settings or {}),
            "credential_orgs": {str(key.id): [str(TEST_ORG_ID)]},
        }
    agent = await db.get_one(Agent, run.agent_id)
    registered = await db.get_one(Model, agent.model_id)
    await db.commit()
    spec = CallSpec("chat", tenant.id, TEST_ORG_ID, TEST_USER_ID, run.agent_id, run.id)
    selected = Route(
        "openai",
        registered.model_name,
        "",
        model_id=registered.id,
        credential_id=key.id,
        transport="agentgateway",
    )
    call = RouteCall(LogicalCall(), spec, selected, 10, 10, sends=1)
    ticket = await PostgresLedger(TestSession, limits="off").open(call)
    return call, ticket


async def _authorize(call: RouteCall, token: str) -> httpx.Response:
    transport = httpx.ASGITransport(app=server.create_app(maker=TestSession))
    headers = {
        GATEWAY: settings.llm_authz_gateway_secret,
        PATH: "/openai/v1/chat/completions",
        MODEL: call.route.model_name,
        "authorization": f"Bearer {token}",
    }
    async with httpx.AsyncClient(transport=transport, base_url="http://authz.test") as client:
        response = await client.post("/authorize/openai", headers=headers)
    assert response.headers["cache-control"] == "no-store"
    assert token not in response.text and SAMPLE not in response.text
    if response.is_error:
        assert KEY not in response.headers
    return response


def _denied(response: httpx.Response, reason: Refusal) -> None:
    assert response.status_code == 403
    assert response.headers[VERDICT] == "denied"
    assert response.headers[REASON] == response.json()["error"]["code"] == reason.value


async def test_a_recorded_attempt_authorizes_one_send_for_sixty_seconds(
    db: AsyncSession,
    running: ConversationRun,
    caplog: pytest.LogCaptureFixture,
) -> None:
    call, ticket = await _record(db, running)
    token = await tokens.issue_token(call, ticket)
    claims = jwt.decode(
        token,
        settings.llm_authz_token_secret,
        algorithms=["HS256"],
        audience=tokens.AUDIENCE,
        issuer=tokens.ISSUER,
    )
    assert claims["exp"] - claims["iat"] == 60
    assert claims["jti"] == str(ticket.attempt_id)
    assert (claims["tid"], claims["oid"]) == (str(TEST_TENANT_ID), str(TEST_ORG_ID))
    assert claims["cid"] == str(call.route.credential_id)
    assert SAMPLE not in str(claims)
    allowed = await _authorize(call, token)
    assert allowed.status_code == 200 and allowed.headers[VERDICT] == "allowed"
    assert allowed.headers[KEY] == SAMPLE
    assert (await db.get_one(Attempt, ticket.attempt_id)).token_used_at is not None
    _denied(await _authorize(call, token), Refusal.TOKEN_USED)
    assert SAMPLE not in caplog.text and token not in caplog.text


@pytest.mark.parametrize(
    ("change", "expected"),
    [
        ("suspended", Refusal.COMPANY),
        ("deletion_scheduled", Refusal.COMPANY),
        ("cancel_requested", Refusal.RUN_ENDED),
        ("model_disabled", Refusal.MODEL),
        ("platform_disabled", Refusal.MODEL),
        ("other_company", Refusal.CREDENTIAL),
        ("expired", Refusal.TOKEN_INVALID),
    ],
)
async def test_send_denials_leave_the_attempt_unused(
    db: AsyncSession,
    running: ConversationRun,
    monkeypatch: pytest.MonkeyPatch,
    change: str,
    expected: Refusal,
) -> None:
    owner = await foreign_tenant(db) if change == "other_company" else TEST_TENANT_ID
    call, ticket = await _record(db, running, owner=owner)
    if change == "expired":
        issued = int(datetime.now(UTC).timestamp()) - 61
        monkeypatch.setattr(tokens, "time", SimpleNamespace(time=lambda: issued))
    token = await tokens.issue_token(call, ticket)
    tenant = await db.get_one(Tenant, TEST_TENANT_ID)
    if change in {"suspended", "deletion_scheduled"}:
        tenant.status = change
    elif change == "cancel_requested":
        running.cancel_requested_at = datetime.now(UTC)
    elif change == "model_disabled":
        selected = await db.get_one(Model, call.route.model_id)
        selected.is_visible = False
    elif change == "platform_disabled":
        await set_limit(db, allow_system_models=False)
    await db.commit()
    _denied(await _authorize(call, token), expected)
    assert (await db.get_one(Attempt, ticket.attempt_id)).token_used_at is None
    if expected is Refusal.COMPANY:
        tenant.status = "active"
        await db.commit()
        assert (await _authorize(call, token)).status_code == 200


async def test_a_database_outage_returns_no_key_and_allows_recovery(
    db: AsyncSession,
    running: ConversationRun,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    call, ticket = await _record(db, running)
    token = await tokens.issue_token(call, ticket)

    async def unavailable(*_args: object, **_kwargs: object) -> str:
        raise ConnectionError("synthetic outage detail")

    with monkeypatch.context() as patch:
        patch.setattr(server, "open_key", unavailable)
        blocked = await _authorize(call, token)
    assert blocked.status_code == 503 and blocked.headers[VERDICT] == "unavailable"
    assert blocked.headers[REASON] == "authorization_unavailable"
    assert "synthetic outage detail" not in blocked.text + caplog.text
    assert token not in caplog.text and SAMPLE not in caplog.text
    assert (await _authorize(call, token)).status_code == 200
