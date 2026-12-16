"""Tool connection card, step 1-3: a token refresh failure is classified, and its result is
committed in its own transaction.

Promises (acceptance 1-A5, 1-A5b, 1-A5c, 1-A6, 1-A6c, 1-A6d, 1-A22, 5-A1; the concurrent
refresh 1-A6b runs on PostgreSQL in ``tests/integration``):

* provider/network trouble (5xx, 429, timeouts, a failed DNS lookup) is ``transient``: the
  credential stays ``active`` and the start answers 503 ``CREDENTIAL_TEMPORARILY_UNAVAILABLE``
  with a ``transient`` requirement (flag on) or the old 422 (flag off);
* a refusal (400/401/403, SSRF guard, missing refresh token) marks the credential
  ``auth_needed`` and that survives the request's rollback, as does a rotated token;
* a refresh that would have to create the company's first data key does not call the
  provider; the key is created after the request transaction;
* discovery and health checks keep their answers, but a transient failure neither marks
  the server unreachable nor the check unhealthy.
"""

import asyncio
import importlib
import logging
import socket
import time
from typing import Any

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import TimeoutError as SATimeoutError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.dispatch_block import TRANSIENT, block_reason
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import oauth_refresh, tenant_encryption
from app.credentials.oauth2_base import classify_refresh_failure
from app.credentials.registry import registry
from app.exceptions import AppError, ValidationError
from app.mcp import auth as mcp_auth
from app.models.credential import Credential
from app.models.credential_audit_log import CredentialAuditLog
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.organization import Tenant
from app.outbound import client as outbound_client
from app.outbound import transport
from app.outbound.client import outbound_http_client
from app.outbound.destination import OutboundBlockedError, OutboundResolveError
from app.security import tenant_keys
from tests.authz.e01_support import add_credential, seed
from tests.authz.f05_support import (
    CALLER,
    bind,
    enforce,
    per_user_server,
    require_links,
    run_config,
    shared_agent,
)
from tests.authz.unit_scope_fixture import TEST_TENANT_ID
from tests.conftest import TestSession

ME = f"user:{CALLER}"
URL = "https://issuer.example/token"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed(db)


@pytest.fixture
def card_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)


def _status(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", URL)
    return httpx.HTTPStatusError(
        f"{code} from provider", request=request, response=httpx.Response(code, request=request)
    )


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (_status(503), "transient"),
        (_status(500), "transient"),
        (_status(429), "transient"),
        (httpx.ConnectTimeout("slow"), "transient"),
        (httpx.ReadTimeout("slow"), "transient"),
        (httpx.ConnectError("refused"), "transient"),
        (httpx.RemoteProtocolError("broken"), "transient"),
        (OutboundResolveError("host could not be resolved"), "transient"),
        (_status(400), "rejected"),
        (_status(401), "rejected"),
        (_status(403), "rejected"),
        (OutboundBlockedError("redirect to a private address"), "rejected"),
        (httpx.UnsupportedProtocol("ftp"), "rejected"),
        (httpx.ProxyError("proxy"), "rejected"),
        (RuntimeError("refresh_token is required"), "rejected"),
        (ValueError("OAuth token response must include access_token"), "rejected"),
    ],
)
def test_refresh_failures_are_classified(exc: BaseException, expected: str) -> None:
    """1-A22 among them: an SSRF block is a refusal, a failed DNS lookup is transient."""
    assert classify_refresh_failure(exc) == expected


async def _no_such_host(host: str, port: int) -> list[str]:
    raise socket.gaierror(socket.EAI_NONAME, "nodename nor servname provided, or not known")


async def _private_only(host: str, port: int) -> list[str]:
    return ["10.0.0.7"]


@pytest.fixture
def no_env_proxies(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(outbound_client, "get_environment_proxies", dict)


@pytest.mark.parametrize(
    ("resolve", "expected"), [(_no_such_host, "transient"), (_private_only, "rejected")]
)
async def test_the_token_clients_own_lookup_failures_are_classified(
    no_env_proxies: None, resolve: Any, expected: str
) -> None:
    """1-A22 as the app's client raises it: the connection pool re-raises the SSRF guard's
    error without its cause."""
    async with outbound_http_client(https_only=True, ssrf_guard=True, resolver=resolve) as client:
        with pytest.raises(OutboundBlockedError) as caught:
            await client.post(URL, data={"grant_type": "refresh_token"})
    assert classify_refresh_failure(caught.value) == expected


async def _expired_oauth(db: AsyncSession, owner: Any = CALLER) -> Credential:
    credential = await add_credential(db, owner=owner, definition_key="mcp_oauth2")
    await tenant_encryption.seal(
        credential,
        {
            "access_token": "old",
            "refresh_token": "refresh-1",
            "expires_at": time.time() - 100,
            "access_token_url": URL,
            "client_id": "cid",
            "authentication": "none",
        },
        db=db,
    )
    await db.commit()
    return credential


def _provider(monkeypatch: pytest.MonkeyPatch, outcome: BaseException | None) -> list[str]:
    calls: list[str] = []

    async def refresh(credentials: dict[str, Any]) -> dict[str, Any]:
        calls.append(str(credentials.get("refresh_token")))
        if outcome is not None:
            raise outcome
        return {
            "access_token": "fresh",
            "refresh_token": "refresh-2",
            "expires_at": time.time() + 3600,
        }

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", refresh)
    return calls


async def _stored(credential_id: Any) -> tuple[str, dict[str, Any]]:
    async with TestSession() as fresh:
        row = await fresh.scalar(select(Credential).where(Credential.id == credential_id))
        assert row is not None
        return row.status, await tenant_encryption.open_payload(row, db=fresh)


@pytest.mark.parametrize("outcome", [_status(503), httpx.ConnectTimeout("slow")])
async def test_provider_trouble_keeps_the_credential_active(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, outcome: BaseException
) -> None:
    """1-A5, 1-A6c: the status is kept with or without the card flag."""
    credential = await _expired_oauth(db)
    _provider(monkeypatch, outcome)
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential.id, user_id=CALLER)
    assert (resolved.status, resolved.error) == ("transient", mcp_auth.TRANSIENT_ERROR)
    assert resolved.credentials is None
    status, payload = await _stored(credential.id)
    assert status == "active" and payload["refresh_token"] == "refresh-1"


async def test_a_refusal_marks_auth_needed_even_when_the_request_rolls_back(
    concurrent_sqlite_sessions: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A6: the verdict is committed in the refresh's own transaction."""
    async with TestSession() as setup:
        credential_id = (await _expired_oauth(setup)).id
    _provider(monkeypatch, _status(400))
    async with TestSession() as request:
        resolved = await mcp_auth.resolve_mcp_auth(
            request, credential_id=credential_id, user_id=CALLER
        )
        await request.rollback()
    assert resolved.status == "auth_needed"
    status, _ = await _stored(credential_id)
    assert status == "auth_needed"
    async with TestSession() as fresh:
        audits = await fresh.scalars(
            select(CredentialAuditLog).where(CredentialAuditLog.credential_id == credential_id)
        )
        assert [row.action for row in audits] == ["refresh"]


async def test_a_rotated_token_survives_the_requests_rollback(
    concurrent_sqlite_sessions: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A5c: the next request uses the stored token and does not refresh again."""
    async with TestSession() as setup:
        credential_id = (await _expired_oauth(setup)).id
    calls = _provider(monkeypatch, None)
    async with TestSession() as request:
        resolved = await mcp_auth.resolve_mcp_auth(
            request, credential_id=credential_id, user_id=CALLER
        )
        assert resolved.headers == {"Authorization": "Bearer fresh"}
        await request.rollback()
    status, payload = await _stored(credential_id)
    assert (status, payload["refresh_token"]) == ("active", "refresh-2")
    async with TestSession() as next_request:
        again = await mcp_auth.resolve_mcp_auth(
            next_request, credential_id=credential_id, user_id=CALLER
        )
    assert again.headers == {"Authorization": "Bearer fresh"}
    assert calls == ["refresh-1"]


async def test_a_missing_company_key_is_made_after_the_request_not_during_it(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A5b: no provider call while the key is missing; the next try refreshes once."""
    credential_id = (await _expired_oauth(db)).id
    monkeypatch.setattr(settings, "tenant_data_keys_enabled", True)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.data_keys = {}
    await db.commit()
    calls = _provider(monkeypatch, None)
    async with oauth_refresh.company_keys_after_transaction():
        resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential_id, user_id=CALLER)
        assert resolved.status == "transient" and resolved.tenant_key_pending
        assert not await tenant_keys.has_active_key(db, TEST_TENANT_ID)
        await db.rollback()
    assert calls == []
    async with TestSession() as fresh:
        assert await tenant_keys.has_active_key(fresh, TEST_TENANT_ID)
    async with TestSession() as retry:
        again = await mcp_auth.resolve_mcp_auth(retry, credential_id=credential_id, user_id=CALLER)
    assert again.headers == {"Authorization": "Bearer fresh"}
    assert calls == ["refresh-1"]


async def test_without_a_collector_the_company_key_is_made_in_the_background(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A5b on paths without the wrapper (schedules, the external API, health checks):
    the key still appears, so the refresh is not transient for ever."""
    credential_id = (await _expired_oauth(db)).id
    monkeypatch.setattr(settings, "tenant_data_keys_enabled", True)
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.data_keys = {}
    await db.commit()
    calls = _provider(monkeypatch, None)
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential_id, user_id=CALLER)
    assert resolved.status == "transient" and resolved.tenant_key_pending
    await db.rollback()
    await asyncio.gather(*oauth_refresh._background)
    async with TestSession() as fresh:
        assert await tenant_keys.has_active_key(fresh, TEST_TENANT_ID)
    assert calls == []


async def test_a_destroyed_company_key_is_not_an_active_key(db: AsyncSession) -> None:
    """Sealing with it would fail after the provider already rotated the token."""
    tenant = await db.get(Tenant, TEST_TENANT_ID)
    assert tenant is not None
    tenant.data_keys = {
        "active_key_id": "k1",
        "destroyed_at": "2026-01-01T00:00:00+00:00",
        "keys": {"k1": {"status": "destroyed", "wrapped": "x"}},
    }
    await db.commit()
    assert not await tenant_keys.has_active_key(db, TEST_TENANT_ID)


@pytest.mark.parametrize("outcome", [None, _status(400)])
async def test_a_failed_commit_of_the_refresh_is_transient_not_a_crash(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    outcome: BaseException | None,
) -> None:
    """1-3: the commit failure is logged as a metric; no token reaches the log."""
    credential_id = (await _expired_oauth(db)).id
    _provider(monkeypatch, outcome)

    monkeypatch.setattr(oauth_refresh, "_audit", _failing_audit)
    caplog.set_level(logging.WARNING, logger="app.credentials.oauth_refresh")
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential_id, user_id=CALLER)
    expected = "transient" if outcome is None else "auth_needed"
    assert resolved.status == expected
    assert "metric=mcp_refresh_commit_failed" in caplog.text
    assert "refresh-2" not in caplog.text and "Bearer" not in caplog.text
    status, payload = await _stored(credential_id)
    assert (status, payload["refresh_token"]) == ("active", "refresh-1")


async def _failing_audit(
    db: AsyncSession, credential: Credential, error: str | None = None
) -> None:
    """A real failed flush: the session must roll back and its rows are expired."""
    db.add(CredentialAuditLog(action="refresh"))
    await db.flush()


async def test_a_credential_gone_under_the_lock_is_not_found(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    credential = await _expired_oauth(db)
    calls = _provider(monkeypatch, None)
    real_scalar = AsyncSession.scalar

    async def vanished(self: AsyncSession, statement: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(statement, "_for_update_arg", None) is not None:
            return None
        return await real_scalar(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "scalar", vanished)
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential.id, user_id=CALLER)
    assert resolved.status == "credential_not_found" and calls == []


async def test_a_refusal_seen_under_the_lock_does_not_call_the_provider_again(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Two starts racing a refusal: the second does not spend the refused token again."""
    credential = await _expired_oauth(db)
    calls = _provider(monkeypatch, None)
    async with TestSession() as other:
        await other.execute(
            update(Credential).where(Credential.id == credential.id).values(status="auth_needed")
        )
        await other.commit()
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential.id, user_id=CALLER)
    assert resolved.status == "auth_needed" and calls == []


_OUTCOMES = {"ok": None, "refused": _status(400), "transient": _status(503)}


@pytest.mark.parametrize("outcome", list(_OUTCOMES))
@pytest.mark.parametrize("change", ["disabled", "expired", None])
async def test_a_connection_the_user_turned_off_before_the_lock_is_not_refreshed(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str | None, outcome: str
) -> None:
    """The request read the credential ``active``; the user turned it off before the refresh
    took the row lock. The provider is not asked, the status stays as the user saved it and
    no value comes back. Unchanged, the same refresh runs once as usual."""
    credential = await _expired_oauth(db)
    calls = _provider(monkeypatch, _OUTCOMES[outcome])
    if change is not None:
        async with TestSession() as other:
            await other.execute(
                update(Credential).where(Credential.id == credential.id).values(status=change)
            )
            await other.commit()
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential.id, user_id=CALLER)
    status, payload = await _stored(credential.id)
    if change is not None:
        assert (len(calls), status, resolved.credentials) == (0, change, None)
        assert resolved.error and resolved.status == "unusable"
        assert payload["refresh_token"] == "refresh-1"
        return
    expected = {"ok": "active", "refused": "auth_needed", "transient": "active"}[outcome]
    assert (len(calls), status) == (1, expected)
    assert (resolved.credentials is not None) == (outcome == "ok")


async def test_a_connection_already_turned_off_is_not_turned_back_on_by_a_refresh(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Flags off, a caller that does not check the status first (an MCP App frame call)
    used to refresh the turned-off connection back to ``active`` (main as well)."""
    credential = await _expired_oauth(db)
    credential.status = "disabled"
    await db.commit()
    calls = _provider(monkeypatch, None)
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential.id, user_id=CALLER)
    status, _ = await _stored(credential.id)
    assert (len(calls), status, resolved.credentials) == (0, "disabled", None)
    assert resolved.error


class _TokenEndpoint:
    """The MCP server's token endpoint answering ``answer`` (a JSON body with 200, or a
    status code)."""

    def __init__(self, answer: dict[str, Any] | int) -> None:
        self.answer, self.calls = answer, 0

    async def post(self, url: str, **_: Any) -> httpx.Response:
        self.calls += 1
        request = httpx.Request("POST", url)
        if isinstance(self.answer, int):
            return httpx.Response(self.answer, request=request)
        return httpx.Response(200, json=self.answer, request=request)

    async def aclose(self) -> None:
        return None


_TOKEN_ANSWERS: dict[str, dict[str, Any] | int] = {
    "token": {"access_token": "fresh", "expires_in": 3600},
    "missing": {"expires_in": 3600},
    "empty": {"access_token": "", "expires_in": 3600},
    "not_a_string": {"access_token": 12345, "expires_in": 3600},
    "object": {"access_token": {"value": "fresh"}, "expires_in": 3600},
    "outage": 503,
}


@pytest.mark.parametrize("answer", list(_TOKEN_ANSWERS))
async def test_a_refresh_answer_without_a_usable_token_needs_reconnecting(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """A 200 answer without an access token string is a refusal (reconnect), not a token;
    an outage stays transient."""
    credential = await _expired_oauth(db)
    endpoint = _TokenEndpoint(_TOKEN_ANSWERS[answer])
    monkeypatch.setattr(
        importlib.import_module("app.credentials.mcp_oauth_discovery"),
        "new_http_client",
        lambda: endpoint,
    )
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential.id, user_id=CALLER)
    status, payload = await _stored(credential.id)
    assert endpoint.calls == 1
    if answer == "token":
        assert (status, payload["access_token"]) == ("active", "fresh")
        assert resolved.headers == {"Authorization": "Bearer fresh"}
    elif answer == "outage":
        assert (status, resolved.status, resolved.credentials) == ("active", "transient", None)
        assert payload["access_token"] == "old"
    else:
        assert (status, resolved.status, resolved.credentials) == (
            "auth_needed",
            "auth_needed",
            None,
        )
        assert payload["access_token"] == "old"


async def test_a_lock_or_pool_timeout_is_transient(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    credential = await _expired_oauth(db)
    calls = _provider(monkeypatch, None)
    real_scalar = AsyncSession.scalar

    async def timed_out(self: AsyncSession, statement: Any, *args: Any, **kwargs: Any) -> Any:
        if getattr(statement, "_for_update_arg", None) is not None:
            raise SATimeoutError("QueuePool limit reached")
        return await real_scalar(self, statement, *args, **kwargs)

    monkeypatch.setattr(AsyncSession, "scalar", timed_out)
    resolved = await mcp_auth.resolve_mcp_auth(db, credential_id=credential.id, user_id=CALLER)
    assert resolved.status == "transient" and calls == []


@pytest.mark.parametrize(
    "entry",
    [
        "app.services.ag_ui_submission:submit_ag_ui_run",
        "app.services.conversation_run_queue_launch:_launch_claimed_input",
        "app.services.ag_ui_deferred_delivery:_start_delivery",
    ],
)
def test_run_start_transactions_prepare_company_keys_after_they_end(entry: str) -> None:
    module, name = entry.split(":")
    assert getattr(getattr(importlib.import_module(module), name), "after_company_keys", False)


async def _start_error(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, *, real_provider: bool = False
) -> tuple[AppError, Any]:
    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    server.credential_definition_key = "mcp_oauth2"
    await bind(db, CALLER, "mcp_server", server.id, await _expired_oauth(db))
    if not real_provider:
        _provider(monkeypatch, _status(503))
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    await require_links(db, agent)
    with pytest.raises(AppError) as caught:
        await run_config(db, agent, authz)
    return caught.value, server


async def test_a_required_tool_that_is_briefly_unreachable_answers_503(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, card_on: None
) -> None:
    """1-A5: 503 ``CREDENTIAL_TEMPORARILY_UNAVAILABLE`` with a ``transient`` requirement."""
    error, server = await _start_error(db, monkeypatch)
    assert (error.status, error.code) == (503, "CREDENTIAL_TEMPORARILY_UNAVAILABLE")
    assert error.message == f"{server.name}에 잠시 연결할 수 없어요."
    [req] = requirements.requirements_of(error)
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == (
        "transient",
        "none",
        "me",
    )
    assert req["resource"] == {"type": "mcp_server", "id": str(server.id), "name": server.name}


async def test_a_failed_lookup_of_the_token_endpoint_answers_503_and_keeps_the_key(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, card_on: None, no_env_proxies: None
) -> None:
    """1-A22, 1-A5: the provider's own refresh request, its DNS lookup failing."""
    monkeypatch.setattr(transport, "system_resolver", _no_such_host)
    error, _ = await _start_error(db, monkeypatch, real_provider=True)
    assert (error.status, error.code) == (503, "CREDENTIAL_TEMPORARILY_UNAVAILABLE")
    [req] = requirements.requirements_of(error)
    assert (req["reason"], req["connect"]["kind"]) == ("transient", "none")
    credential_id = await db.scalar(
        select(Credential.id).where(Credential.definition_key == "mcp_oauth2")
    )
    status, payload = await _stored(credential_id)
    assert status == "active" and payload["refresh_token"] == "refresh-1"
    async with TestSession() as fresh:
        audits = await fresh.scalars(
            select(CredentialAuditLog).where(CredentialAuditLog.credential_id == credential_id)
        )
        assert list(audits) == []


async def test_a_token_endpoint_resolving_only_to_a_private_address_is_a_refusal(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, card_on: None, no_env_proxies: None
) -> None:
    """1-A22: the SSRF guard's refusal of the provider's own refresh request asks the user to
    reconnect, and the credential is marked ``auth_needed``."""
    monkeypatch.setattr(transport, "system_resolver", _private_only)
    error, _ = await _start_error(db, monkeypatch, real_provider=True)
    assert (error.status, error.code) == (422, "MCP_CREDENTIAL_AUTH_NEEDED")
    [req] = requirements.requirements_of(error)
    assert (req["reason"], req["connect"]["kind"]) == ("expired", "oauth")
    credential_id = await db.scalar(
        select(Credential.id).where(Credential.definition_key == "mcp_oauth2")
    )
    status, _ = await _stored(credential_id)
    assert status == "auth_needed"
    async with TestSession() as fresh:
        audits = await fresh.scalars(
            select(CredentialAuditLog).where(CredentialAuditLog.credential_id == credential_id)
        )
        assert [row.action for row in audits] == ["refresh"]


async def test_without_the_flag_provider_trouble_is_the_old_422(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A6c: the response is unchanged, only the credential's status is kept."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    error, _ = await _start_error(db, monkeypatch)
    assert (error.status, error.code) == (422, "MCP_CREDENTIAL_AUTH_NEEDED")
    assert error.details is None


@pytest.mark.parametrize(
    ("outcome", "answer"),
    [
        (_status(400), (422, "MCP_CREDENTIAL_AUTH_NEEDED", "expired")),
        (_status(503), (503, "CREDENTIAL_TEMPORARILY_UNAVAILABLE", "transient")),
    ],
)
async def test_a_required_servers_refresh_error_names_the_tools_it_takes_out(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    card_on: None,
    outcome: BaseException,
    answer: tuple[int, str, str],
) -> None:
    """Contract: an ``mcp_server`` requirement lists the server's tools the agent uses, on a
    refused refresh (422) and on provider trouble (503) alike."""
    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    server.credential_definition_key = "mcp_oauth2"
    search = McpTool(server_id=server.id, name="srv-search", input_schema={})
    db.add(search)
    await db.flush()
    db.add(AgentMcpToolLink(agent_id=agent.id, mcp_tool_id=search.id))
    await bind(db, CALLER, "mcp_server", server.id, await _expired_oauth(db))
    _provider(monkeypatch, outcome)
    authz = enforce(
        (ME, "can_run", f"agent:{agent.id}"), (ME, "can_use", f"mcp_server:{server.id}")
    )
    await require_links(db, agent)
    with pytest.raises(AppError) as caught:
        await run_config(db, agent, authz)
    [req] = requirements.requirements_of(caught.value)
    assert (caught.value.status, caught.value.code, req["reason"]) == answer
    assert sorted(req["tool_names"]) == ["srv-search", "srv-tool"]


@pytest.mark.parametrize("card", [False, True])
def test_scheduled_runs_record_connection_block_reasons(
    monkeypatch: pytest.MonkeyPatch, card: bool
) -> None:
    """5-A1: a refused refresh blocks as ``auth_required``, provider trouble as
    ``connection_unavailable`` (transient: it never counts toward the auto pause)."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", card)
    unavailable = AppError("CREDENTIAL_TEMPORARILY_UNAVAILABLE", "x", 503)
    assert block_reason(unavailable) == "connection_unavailable"
    assert "connection_unavailable" in TRANSIENT
    refused = ValidationError("MCP_CREDENTIAL_AUTH_NEEDED", "x")
    skill = AppError("MARKETPLACE_CREDENTIAL_REQUIRED", "x", 409)
    assert block_reason(refused) == ("auth_required" if card else None)
    assert block_reason(skill) == ("auth_required" if card else None)


def test_an_unusable_shared_credential_blocks_as_auth_required(card_on: None) -> None:
    from app.credentials.run_resolution import subject_mismatch

    item = requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id="s",
        resource_name="Confluence",
        subject_user_id="owner",
        requester_user_id="caller",
        connect_kind="oauth",
    )
    assert block_reason(subject_mismatch(reason="shared_unusable", connection=item)) == (
        "auth_required"
    )
    assert block_reason(subject_mismatch(reason="identity")) is None


async def test_discovery_keeps_the_server_status_on_provider_trouble(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A6d: the probe answer is the same error; the server does not become unreachable."""
    from app.mcp import discovery

    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    server.status = "connected"
    await db.commit()

    async def probe(*_: object) -> dict[str, Any]:
        return {
            "success": False,
            "server_info": {},
            "tools": [],
            "error": mcp_auth.TRANSIENT_ERROR,
            "status": "transient",
        }

    monkeypatch.setattr(discovery, "_probe", probe)
    result = await discovery.test_server(db, server)
    assert result["error"] == mcp_auth.TRANSIENT_ERROR
    assert server.status == "connected"


async def test_a_health_check_on_provider_trouble_is_degraded_and_keeps_the_status(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """1-A6d: degraded (not unhealthy), and readiness keeps reading ``connected``."""
    from app.services import health_check

    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    server.status, server.url = "connected", "https://mcp.example/mcp"
    await db.commit()

    async def transient(*_: object, **__: object) -> mcp_auth.ResolvedMcpAuth:
        return mcp_auth.ResolvedMcpAuth(
            credentials=None, headers={}, error=mcp_auth.TRANSIENT_ERROR, status="transient"
        )

    async def scope(*_: object, **__: object) -> None:
        return None

    monkeypatch.setattr(health_check, "resolve_mcp_auth", transient)
    monkeypatch.setattr(health_check, "require_mcp_probe_scope", scope)
    history = await health_check.check_mcp_server(db, server=server, credential=None)
    assert history.status == "degraded"
    assert server.status == "connected"


@pytest.mark.parametrize("surface", ["discovery", "health_check"])
async def test_a_check_of_a_turned_off_connection_reads_as_a_connection_problem(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, surface: str
) -> None:
    """A server check does not refresh the user's turned-off connection back on; the server
    reads as needing its connection (not unreachable)."""
    from app.mcp import discovery
    from app.services import health_check

    agent = await shared_agent(db)
    server = await per_user_server(db, agent)
    credential = await _expired_oauth(db)
    credential.status = "disabled"
    server.status, server.url = "connected", "https://mcp.example/mcp"
    server.credential_id = credential.id
    await db.commit()
    calls = _provider(monkeypatch, None)

    async def scope(*_: object, **__: object) -> Credential:
        return credential

    monkeypatch.setattr(discovery, "require_mcp_probe_scope", scope)
    monkeypatch.setattr(health_check, "require_mcp_probe_scope", scope)
    if surface == "discovery":
        await discovery.test_server(db, server)
    else:
        history = await health_check.check_mcp_server(db, server=server, credential=credential)
        assert history.status == "degraded"
    assert server.status == "auth_needed"
    status, _ = await _stored(credential.id)
    assert (calls, status) == ([], "disabled")
