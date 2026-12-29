"""A provider key or webhook token stays out of addresses, stored results, answers and logs.

Every key below is made up and every request is answered by ``httpx.MockTransport``.
"""

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import tool_factory
from app.credentials import tester
from app.credentials.creation import CredentialCreation
from app.credentials.registry import registry
from app.credentials.tester import CredentialTester
from app.hooks.builtin.audit_hook import AuditHook
from app.hooks.builtin.logging_hook import LoggingHook
from app.hooks.registry import HookRegistry
from app.llm_gateway import adapters
from app.models.audit_event import AuditEvent
from app.models.credential import Credential
from app.models.credential_audit_log import CredentialAuditLog
from app.models.tool import Tool
from app.outbound.client import outbound_http_client
from app.tool_gateway.executors import http as http_executor
from app.tools.definitions import google_search
from app.tools.domain import ToolRunContext
from tests.authz.d04_support import (
    OTHER_USER_ID,
    AuthzSwitch,
    allow,
    authz,
    grant_to_me,
    seed_scope,
)
from tests.authz.unit_scope_fixture import (
    TEST_TENANT_ID,
    create_test_credential,
    unit_context,
)
from tests.conftest import TEST_USER_ID, TestSession

__all__ = ["authz"]

KEY = "made-up-google-key-123"
GOOGLE = {"api_key": KEY, "cse_id": "demo"}
WEBHOOK = f"https://chat.googleapis.com/v1/spaces/x/messages?key={KEY}&token=made-up-token"


@pytest.fixture(autouse=True)
async def _scope(db: AsyncSession) -> None:
    await seed_scope(db)


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    """Requests of a connection test; each is answered with 200."""
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"models": []})

    monkeypatch.setattr(
        tester,
        "outbound_http_client",
        lambda **kwargs: outbound_http_client(**kwargs, transport=httpx.MockTransport(answer)),
    )
    return sent


async def _google_credential(db: AsyncSession, owner=TEST_USER_ID, key: str = "google_genai"):
    row = await create_test_credential(
        db, CredentialCreation(key, "g", GOOGLE), unit_context(owner)
    )
    await db.commit()
    return row


@pytest.mark.parametrize("key", ["google_genai", "google_search"])
async def test_connection_test_sends_the_key_in_a_header(
    requests: list[httpx.Request], key: str
) -> None:
    result = await CredentialTester().run(registry.require(key), GOOGLE)
    assert (result.success, result.http_status) == (True, 200)
    assert KEY not in json.dumps(result.to_dict())
    assert requests[0].headers["x-goog-api-key"] == KEY
    assert KEY not in str(requests[0].url)
    if key == "google_search":
        assert dict(requests[0].url.params) == {"q": "test", "cx": "demo"}


@pytest.mark.parametrize("key", ["google_genai", "google_search", "openai"])
async def test_a_key_that_cannot_be_a_header_is_not_repeated(
    requests: list[httpx.Request], key: str
) -> None:
    """The HTTP library's own refusal quotes the whole header value."""
    for broken in (f"{KEY}\nrest", f"{KEY}키"):
        result = await CredentialTester().run(registry.require(key), {**GOOGLE, "api_key": broken})
        assert (result.success, result.details) == (False, {"reason": "invalid_header_value"})
        assert "다시 복사해" in result.message and KEY not in result.message
    assert not requests


async def test_spaces_pasted_around_a_key_are_not_sent(requests: list[httpx.Request]) -> None:
    data = {"api_key": f" {KEY}\n"}
    assert (await CredentialTester().run(registry.require("google_genai"), data)).success
    assert requests[0].headers["x-goog-api-key"] == KEY


@pytest.mark.parametrize("provider", ["google_genai", "openai", "openrouter", "openai_compatible"])
async def test_model_discovery_does_not_repeat_a_key_that_cannot_be_a_header(
    client: AsyncClient, db: AsyncSession, provider: str
) -> None:
    data = {"api_key": f"{KEY}\nrest", "base_url": "https://models.example/v1"}
    creation = CredentialCreation(provider, "g", data)
    row = await create_test_credential(db, creation, unit_context(TEST_USER_ID))
    await db.commit()
    answer = await client.post(f"/api/credentials/{row.id}/discover-models")
    assert answer.status_code == 400
    assert "다시 복사해" in answer.text and KEY not in answer.text


async def test_a_query_is_left_out_of_the_stored_address(requests: list[httpx.Request]) -> None:
    """The next definition that must send its key in the query does not store it either."""
    result = await CredentialTester().run(registry.require("google_search"), GOOGLE)
    assert requests[0].url.query
    assert result.details["url"] == "https://www.googleapis.com/customsearch/v1"


@pytest.mark.parametrize("key", ["google_genai", "google_search"])
async def test_saved_result_and_answers_do_not_hold_the_key(
    client: AsyncClient, db: AsyncSession, requests: list[httpx.Request], key: str
) -> None:
    path = f"/api/credentials/{(await _google_credential(db, key=key)).id}"
    tested = await client.post(f"{path}/test")
    assert (tested.status_code, tested.json()["success"]) == (200, True)
    shown = await client.get(path)
    assert shown.json()["last_test_result"]["details"]["status_code"] == 200
    async with TestSession() as fresh:
        saved = (await fresh.execute(select(Credential.last_test_result))).scalar_one()
    assert saved is not None and saved["success"] is True
    assert not any(KEY in text for text in (tested.text, shown.text, json.dumps(saved)))


@pytest.mark.parametrize("owner", [TEST_USER_ID, OTHER_USER_ID], ids=["owner", "can_use"])
async def test_failed_model_discovery_does_not_show_the_key(
    client: AsyncClient, db: AsyncSession, authz: AuthzSwitch, monkeypatch, owner
) -> None:
    row = await _google_credential(db, owner)
    if owner == OTHER_USER_ID:
        await grant_to_me(db, "credential", row.id)
        authz.use(allow(("can_use", f"credential:{row.id}")))
    sent: list[httpx.Request] = []

    def refuse(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(400, json={"error": {}})

    monkeypatch.setattr(
        adapters,
        "outbound_http_client",
        lambda **kwargs: outbound_http_client(**kwargs, transport=httpx.MockTransport(refuse)),
    )
    answer = await client.post(f"/api/credentials/{row.id}/discover-models")
    assert answer.status_code == 502
    assert "400 Bad Request" in answer.text
    assert KEY not in answer.text
    assert sent[0].headers["x-goog-api-key"] == KEY
    assert KEY not in str(sent[0].url)


@pytest.mark.parametrize(
    ("kind", "options"),
    [("web", {}), ("image", {"searchType": "image"}), ("news", {"tbm": "nws"})],
)
async def test_google_search_sends_the_key_in_a_header(kind: str, options: dict[str, str]) -> None:
    sent: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return httpx.Response(200, json={"items": [{"title": "result"}]})

    runner = getattr(google_search, f"{kind}_definition").runner
    async with httpx.AsyncClient(transport=httpx.MockTransport(answer)) as http:
        result = await runner(
            ToolRunContext(
                parameters={"query": "moldy", "num": 3}, credentials=GOOGLE, http_client=http
            )
        )
    assert result["items"] == [{"title": "result"}]
    assert sent[0].headers["x-goog-api-key"] == KEY
    assert dict(sent[0].url.params) == {"q": "moldy", "num": "3", "cx": "demo", **options}


@pytest.mark.parametrize(
    ("definition_key", "credentials", "arguments", "address"),
    [
        (
            "google_search_web",
            GOOGLE,
            {"query": "salary"},
            "https://www.googleapis.com/customsearch/v1",
        ),
        (
            "google_chat_message",
            {"token": WEBHOOK},
            {"message": "hi"},
            "https://chat.googleapis.com/v1/spaces/x/messages",
        ),
    ],
)
async def test_failed_agent_tool_call_logs_the_address_and_audits_only_the_status(
    db: AsyncSession,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    definition_key: str,
    credentials: dict[str, Any],
    arguments: dict[str, Any],
    address: str,
) -> None:
    row = await _google_credential(db)
    registered = Tool(
        user_id=TEST_USER_ID,
        org_id=row.org_id,
        tenant_id=TEST_TENANT_ID,
        definition_key=definition_key,
        name="example",
        parameters={},
        credential_id=row.id,
        credential_mode="shared",
        credential_definition_key=row.definition_key,
    )
    from tests.tool_gateway.dispatch_policy import allow_registered_call

    db.add(registered)
    await allow_registered_call(db, registered)
    hooks = HookRegistry()
    hooks.register(LoggingHook())
    hooks.register(AuditHook())
    monkeypatch.setattr(http_executor, "hooks", hooks)
    monkeypatch.setattr("app.hooks.builtin.audit_hook.async_session", TestSession)
    refuse = httpx.MockTransport(lambda _request: httpx.Response(400, json={"error": {}}))
    async with httpx.AsyncClient(transport=refuse) as http:
        monkeypatch.setattr(tool_factory, "get_tool_http_client", lambda: http)
        tool = tool_factory.create_tool_for_runtime(
            {
                "definition_key": definition_key,
                "name": "example",
                "tool_id": str(registered.id),
                "credential_id": str(row.id),
                "credentials": credentials,
                "credential_destination": {"allowed_hosts": [httpx.URL(address).host]},
                "user_id": str(TEST_USER_ID),
                "tenant_id": str(TEST_TENANT_ID),
            }
        )
        assert tool is not None
        result = await tool.ainvoke(arguments)
    assert result == "[Tool Error] example: HTTP 400"

    async with TestSession() as fresh:
        log = await fresh.scalar(
            select(CredentialAuditLog.error).where(CredentialAuditLog.action == "invoke")
        )
        event = await fresh.scalar(
            select(AuditEvent.reason_message).where(AuditEvent.action == "credential.invoke")
        )
    hook_log = next(r.getMessage() for r in caplog.records if "hook.failure" in r.getMessage())
    assert log == event == "http_400"
    assert "400 Bad Request" in hook_log and f"'{address}'" in hook_log
    assert not any(secret in hook_log for secret in (KEY, "made-up-token", "salary"))


_SEND = f"""
import asyncio, logging, httpx, httpx2
from app.tools.definitions.google_chat_message import definition
from app.tools.domain import ToolRunContext

async def send(*_args):
    answer = httpx.MockTransport(lambda request: httpx.Response(200, json={{}}))
    async with httpx.AsyncClient(transport=answer) as http:
        context = ToolRunContext(
            parameters={{"message": "hi"}}, credentials={{"token": {WEBHOOK!r}}}, http_client=http
        )
        result = await definition.runner(context)
    accept = httpx2.MockTransport(lambda request: httpx2.Response(200))
    async with httpx2.AsyncClient(transport=accept) as mcp:
        await mcp.get("https://mcp.example/?token=made-up-token")
    logging.getLogger("app.probe").info("delivered=%s", result["delivered"])
"""


@pytest.mark.parametrize(
    "start",
    [
        "import app.main\nasyncio.run(send())",
        "from app.jobs import worker\nworker.serve = send\nworker.main([])",
    ],
    ids=["server", "worker"],
)
def test_process_logs_leave_out_request_addresses(start: str) -> None:
    """Each process sets up its own logging, so each starts in a fresh interpreter."""
    done = subprocess.run(
        [sys.executable, "-c", f"{_SEND}\n{start}"],
        cwd=Path(__file__).parents[1],
        capture_output=True,
        text=True,
        check=False,
        timeout=120,
    )
    assert done.returncode == 0, done.stderr
    assert "[INFO] app.probe: delivered=True" in done.stderr
    assert "chat.googleapis.com" not in done.stderr
    assert "mcp.example" not in done.stderr
