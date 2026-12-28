"""Tool connection card, step 3-5: a built-in OAuth tool's expired token is refreshed before
the run, with the card flag.

3-A8: an expired Gmail token is refreshed before the tool runs and the mail is sent once
with the new token; a refused refresh leaves the credential ``auth_needed`` and the start
answers the connection card (``credential_binding_required`` 409, reason ``unusable``,
requirement ``expired``/``oauth``).
3-A14: with the card flag off nothing is refreshed before the run (today's behaviour).
Provider trouble answers 503 ``CREDENTIAL_TEMPORARILY_UNAVAILABLE`` (``transient``/``none``);
another member's shared credential asks its owner; a company credential no one can
reconnect is not a connection requirement.
"""

from __future__ import annotations

import importlib
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.tool_factory import create_tool_for_runtime
from app.config import settings
from app.credentials import connection_requirements as requirements
from app.credentials import oauth_refresh, run_resolution, tenant_encryption
from app.credentials.registry import registry
from app.credentials.run_resolution import credentials_as_stored
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.tool import AgentToolLink, Tool
from app.services import chat_service
from tests.authz.d04_support import add_tool
from tests.authz.e01_support import seed
from tests.authz.f05_support import (
    CALLER,
    OWNER,
    bind,
    enforce,
    identity,
    loaded,
    require_links,
    run_config,
    shared_agent,
)
from tests.authz.p14_mock_gmail import DEFINITION, MAIL, MockGmail, gmail_credential
from tests.authz.unit_scope_fixture import TEST_TENANT_ID, unit_context
from tests.conftest import TestSession
from tests.tool_gateway.dispatch_policy import allow_registered_call

ME = f"user:{CALLER}"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> None:
    await seed(db)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr("app.hooks.builtin.audit_hook.async_session", TestSession)


def _refusal(code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://oauth2.googleapis.com/token")
    return httpx.HTTPStatusError(
        f"{code} from Google", request=request, response=httpx.Response(code, request=request)
    )


def _google(monkeypatch: pytest.MonkeyPatch, outcome: BaseException | None) -> list[str]:
    """Google's token endpoint: a new access token, or ``outcome`` raised."""
    calls: list[str] = []

    async def refresh(credentials: dict[str, Any]) -> dict[str, Any]:
        calls.append(str(credentials.get("refresh_token")))
        if outcome is not None:
            raise outcome
        return {"access_token": "fresh-token", "expires_at": time.time() + 3600}

    monkeypatch.setattr(registry.require(DEFINITION), "pre_authentication", refresh)
    return calls


async def _gmail_tool(
    db: AsyncSession, agent: Any, *, credential: Credential | None = None, required: bool = True
) -> Tool:
    """Gmail on the agent: the caller's own connection (``per_user``), or the shared
    ``credential`` of the tool's owner."""
    tool = await add_tool(db, owner=OWNER, name="Gmail 보내기")
    tool.definition_key, tool.parameters = "gmail_send", dict(MAIL)
    tool.credential_definition_key = DEFINITION
    tool.credential_mode = "shared" if credential is not None else "per_user"
    tool.credential_id = credential.id if credential is not None else None
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id, required=required))
    await db.commit()
    return tool


async def _my_gmail(db: AsyncSession, *, required: bool = True) -> tuple[Any, Tool, Credential]:
    agent = await shared_agent(db)
    tool = await _gmail_tool(db, agent, required=required)
    credential = await gmail_credential(db, CALLER, "expired-token", expires_in=-100)
    await bind(db, CALLER, "tool", tool.id, credential)
    return agent, tool, credential


def _authz(agent: Any, *tools: Tool) -> Any:
    return enforce(
        (ME, "can_run", f"agent:{agent.id}"), *((ME, "can_use", f"tool:{t.id}") for t in tools)
    )


async def _stored(credential_id: UUID) -> tuple[str, dict[str, Any]]:
    async with TestSession() as fresh:
        row = await fresh.scalar(select(Credential).where(Credential.id == credential_id))
        assert row is not None
        return row.status, await tenant_encryption.open_payload(row, db=fresh)


async def _start_error(db: AsyncSession, agent: Any, tool: Tool) -> AppError:
    await require_links(db, agent)
    with pytest.raises(AppError) as caught:
        await run_config(db, agent, _authz(agent, tool))
    return caught.value


async def test_an_expired_gmail_token_is_refreshed_before_the_run_and_the_mail_sent_once(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3-A8."""
    agent, tool, credential = await _my_gmail(db)
    await allow_registered_call(db, tool)
    calls = _google(monkeypatch, None)
    gmail = MockGmail(accepted="fresh-token")
    gmail.install(monkeypatch)

    [entry] = await run_config(db, agent, _authz(agent, tool))
    assert calls == ["refresh-1"]
    assert entry["credentials"]["access_token"] == "fresh-token"
    status, payload = await _stored(credential.id)
    assert (status, payload["access_token"]) == ("active", "fresh-token")
    sender = create_tool_for_runtime(entry)
    assert sender is not None
    result = await sender.ainvoke({})

    assert result["message_id"] == "message-1"
    assert gmail.tokens == ["fresh-token"]


async def test_two_tools_on_one_connection_refresh_it_once(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, tool, credential = await _my_gmail(db)
    second = await _gmail_tool(db, agent)
    await bind(db, CALLER, "tool", second.id, credential)
    calls = _google(monkeypatch, None)

    entries = await run_config(db, agent, _authz(agent, tool, second))

    assert calls == ["refresh-1"]
    assert [e["credentials"]["access_token"] for e in entries] == ["fresh-token"] * 2


async def test_a_refused_refresh_marks_the_connection_and_shows_the_card(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3-A8: ``credential_binding_required`` (reason ``unusable``), ``expired``/``oauth``."""
    agent, tool, credential = await _my_gmail(db)
    calls = _google(monkeypatch, _refusal(400))
    credential_id, tool_id = credential.id, tool.id

    error = await _start_error(db, agent, tool)
    await db.rollback()

    assert (error.status, error.code) == (409, "credential_binding_required")
    assert (error.details or {})["resources"] == [
        {"resource_type": "tool", "resource_id": str(tool_id), "reason": "unusable"}
    ]
    [req] = requirements.requirements_of(error)
    assert (req["reason"], req["fixable_by"], req["required"]) == ("expired", "me", True)
    assert (req["connect"]["kind"], req["connect"]["credential_id"]) == (
        "oauth",
        str(credential_id),
    )
    assert req["resource"] == {"type": "tool", "id": str(tool_id), "name": "Gmail 보내기"}
    assert req["tool_names"] == ["Gmail 보내기"]
    assert calls == ["refresh-1"]
    status, payload = await _stored(credential_id)
    assert (status, payload["access_token"]) == ("auth_needed", "expired-token")


async def test_an_optional_tool_with_a_refused_refresh_is_left_out_with_its_card(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent, tool, _credential = await _my_gmail(db, required=False)
    _google(monkeypatch, _refusal(401))
    skipped: list[dict[str, Any]] = []

    configs = await chat_service.build_tools_config(
        await loaded(db, agent),
        context=unit_context(CALLER),
        db=db,
        identity=identity(agent, CALLER),
        authz=_authz(agent, tool),
        skipped=skipped,
    )

    assert configs == []
    [item] = skipped
    assert (item["reason"], item["required"], item["connect"]["kind"]) == (
        "expired",
        False,
        "oauth",
    )


@pytest.mark.parametrize("outcome", [_refusal(503), httpx.ConnectTimeout("slow")])
async def test_provider_trouble_answers_503_and_keeps_the_connection(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, outcome: BaseException
) -> None:
    agent, tool, credential = await _my_gmail(db)
    _google(monkeypatch, outcome)

    error = await _start_error(db, agent, tool)

    assert (error.status, error.code) == (503, "CREDENTIAL_TEMPORARILY_UNAVAILABLE")
    assert error.message == "Gmail 보내기에 잠시 연결할 수 없어요."
    [req] = requirements.requirements_of(error)
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == ("transient", "none", "me")
    assert req["resource"] == {"type": "tool", "id": str(tool.id), "name": "Gmail 보내기"}
    status, payload = await _stored(credential.id)
    assert (status, payload["access_token"]) == ("active", "expired-token")


@pytest.mark.parametrize(
    "outcome", [None, _refusal(400), _refusal(503)], ids=["ok", "refused", "transient"]
)
@pytest.mark.parametrize("change", ["disabled", None], ids=["turned_off", "unchanged"])
async def test_a_connection_turned_off_before_the_refresh_lock_is_not_refreshed(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    change: str | None,
    outcome: BaseException | None,
) -> None:
    """The run read the connection ``active``; the user turned it off before the refresh took
    the row lock: no call to Google, still ``disabled``, no token reaches the tool."""
    agent, tool, credential = await _my_gmail(db)
    calls = _google(monkeypatch, outcome)
    credential_id = credential.id
    original = oauth_refresh._refresh_in_own_session

    async def turned_off_first(item: Credential) -> Any:
        if change is not None:
            async with TestSession() as other:
                await other.execute(
                    update(Credential).where(Credential.id == credential_id).values(status=change)
                )
                await other.commit()
        return await original(item)

    monkeypatch.setattr(oauth_refresh, "_refresh_in_own_session", turned_off_first)
    entries: list[dict[str, Any]] = []
    error: AppError | None = None
    try:
        entries = await run_config(db, agent, _authz(agent, tool))
    except AppError as caught:
        error = caught
    status, payload = await _stored(credential_id)
    if change is not None:
        assert (len(calls), status, entries) == (0, "disabled", [])
        assert error is not None and error.code == "credential_binding_required"
        assert payload["access_token"] == "expired-token"
        return
    assert len(calls) == 1
    if outcome is None:
        assert error is None and status == "active"
        assert [e["credentials"]["access_token"] for e in entries] == ["fresh-token"]
    else:
        assert error is not None and entries == []
        assert status == ("auth_needed" if error.status == 409 else "active")


_GOOGLE_ANSWERS: dict[str, dict[str, Any] | int] = {
    "token": {"access_token": "fresh-token", "expires_in": 3600},
    "missing": {"expires_in": 3600},
    "empty": {"access_token": "", "expires_in": 3600},
    "not_a_string": {"access_token": 12345, "expires_in": 3600},
    "outage": 503,
}


@pytest.mark.parametrize("answer", list(_GOOGLE_ANSWERS))
async def test_a_google_answer_without_a_usable_token_shows_the_reconnect_card(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, answer: str
) -> None:
    """A 200 answer without an access token string is not stored and does not make the tool
    ready: the connection is ``auth_needed`` and the start shows the reconnect card."""
    agent, tool, credential = await _my_gmail(db)
    calls: list[str] = []
    body = _GOOGLE_ANSWERS[answer]

    class _Client:
        async def post(self, url: str, **_: Any) -> httpx.Response:
            calls.append(url)
            request = httpx.Request("POST", url)
            if isinstance(body, int):
                return httpx.Response(body, request=request)
            return httpx.Response(200, json=body, request=request)

    @asynccontextmanager
    async def client(*_args: Any, **_kwargs: Any) -> AsyncIterator[_Client]:
        yield _Client()

    monkeypatch.setattr(
        importlib.import_module("app.credentials.definitions.google_workspace_oauth2"),
        "outbound_http_client",
        client,
    )
    if answer == "token":
        [entry] = await run_config(db, agent, _authz(agent, tool))
        assert entry["credentials"]["access_token"] == "fresh-token"
        status, payload = await _stored(credential.id)
        assert (len(calls), status, payload["access_token"]) == (1, "active", "fresh-token")
        return
    error = await _start_error(db, agent, tool)
    status, payload = await _stored(credential.id)
    assert (len(calls), payload["access_token"]) == (1, "expired-token")
    if answer == "outage":
        assert (error.status, error.code, status) == (
            503,
            "CREDENTIAL_TEMPORARILY_UNAVAILABLE",
            "active",
        )
        return
    assert (error.status, error.code, status) == (409, "credential_binding_required", "auth_needed")
    [req] = requirements.requirements_of(error)
    assert (req["reason"], req["connect"]["kind"], req["fixable_by"]) == ("expired", "oauth", "me")


async def test_another_members_shared_connection_asks_its_owner(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    agent = await shared_agent(db)
    owned = await gmail_credential(db, OWNER, "expired-token", expires_in=-100)
    tool = await _gmail_tool(db, agent, credential=owned)
    _google(monkeypatch, _refusal(400))

    error = await _start_error(db, agent, tool)

    assert error.code == "credential_binding_required"
    [req] = requirements.requirements_of(error)
    assert (req["reason"], req["fixable_by"], req["connect"]["kind"]) == (
        "owner_repair",
        "owner",
        "notify_owner",
    )
    status, _ = await _stored(owned.id)
    assert status == "auth_needed"


async def _company_gmail(db: AsyncSession, monkeypatch: pytest.MonkeyPatch) -> Credential:
    company = Credential(
        id=uuid4(),
        user_id=None,
        org_id=None,
        tenant_id=TEST_TENANT_ID,
        scope="tenant",
        definition_key=DEFINITION,
        name="company Google",
        is_shared=False,
        is_system=True,
        status="active",
    )
    await tenant_encryption.seal(
        company,
        {
            "access_token": "expired-token",
            "refresh_token": "refresh-1",
            "client_id": "client-1",
            "client_secret": "client-secret-1",
            "expires_at": time.time() - 100,
        },
        db=db,
    )
    db.add(company)
    await db.commit()

    async def usable(*_: object, **__: object) -> bool:
        return True

    monkeypatch.setattr(run_resolution, "company_credential_usable", usable)
    return company


@pytest.mark.parametrize("required", [True, False])
async def test_a_refused_company_connection_is_not_a_card(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, required: bool
) -> None:
    """No one reconnects a company credential from a card: a required tool fails with the
    same error as an MCP server's, an optional one is left out with no button."""
    agent = await shared_agent(db)
    company = await _company_gmail(db, monkeypatch)
    tool = await _gmail_tool(db, agent, credential=company, required=required)
    _google(monkeypatch, _refusal(400))
    if required:
        error = await _start_error(db, agent, tool)
        assert error.code == "MCP_CREDENTIAL_AUTH_NEEDED"
        assert (
            error.message == "Gmail 보내기 회사 계정 연결을 쓸 수 없어요. 관리자에게 알려 주세요."
        )
        assert requirements.requirements_of(error) == []
    else:
        skipped: list[dict[str, Any]] = []
        configs = await chat_service.build_tools_config(
            await loaded(db, agent),
            context=unit_context(CALLER),
            db=db,
            identity=identity(agent, CALLER),
            authz=_authz(agent, tool),
            skipped=skipped,
        )
        assert configs == []
        [item] = skipped
        assert (item["reason"], item["connect"]["kind"]) == ("owner_repair", "none")
    status, _ = await _stored(company.id)
    assert status == "auth_needed"


async def test_without_the_card_flag_the_stored_token_is_used(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """3-A14: no refresh before the run; the tool gets the stored token as today."""
    monkeypatch.setattr(settings, "tool_connection_card_enabled", False)
    agent, tool, credential = await _my_gmail(db)
    calls = _google(monkeypatch, None)

    [entry] = await run_config(db, agent, _authz(agent, tool))

    assert calls == []
    assert entry["credentials"]["access_token"] == "expired-token"
    status, payload = await _stored(credential.id)
    assert (status, payload["access_token"]) == ("active", "expired-token")


@pytest.mark.parametrize("path", ["read_only", "as_stored"])
async def test_masking_and_recovery_read_the_token_as_stored(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    """Response masking (read-only) never refreshes; a recovery generation resolves what the
    first generation pinned."""
    agent, tool, _credential = await _my_gmail(db)
    calls = _google(monkeypatch, None)

    if path == "read_only":
        [entry] = await run_config(db, agent, _authz(agent, tool), read_only=True)
    else:
        with credentials_as_stored():
            [entry] = await run_config(db, agent, _authz(agent, tool))

    assert calls == []
    assert entry["credentials"]["access_token"] == "expired-token"
