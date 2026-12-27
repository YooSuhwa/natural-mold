"""Why a wait went back to ``waiting`` (``last_outcome``), owner notices of a wait (2-6),
and the OAuth callback's check request (2-5, D6)."""

from __future__ import annotations

import hashlib
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import httpx
import pytest
from httpx import AsyncClient
from langgraph.checkpoint.memory import InMemorySaver
from sqlalchemy.ext.asyncio import AsyncSession

from app import scheduler_tool_connection_waits as job
from app.agent_runtime.runtime import connection_guard_items as guard_items
from app.credentials import connection_requirements as requirements
from app.credentials import tenant_encryption
from app.credentials.creation import CredentialCreation
from app.credentials.registry import registry
from app.models.conversation import Conversation
from app.models.conversation_run import utc_now_naive
from app.models.credential import Credential
from app.models.credential_oauth_state import CredentialOAuthState
from app.models.mcp_server import McpServer
from app.models.mcp_tool import AgentMcpToolLink, McpTool
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool_connection_wait import ToolConnectionWait
from app.services import conversation_run_service
from app.services import tool_connection_wait_worker as worker
from app.services import tool_connection_waits as wait_service
from app.services.ag_ui_snapshot import load_ag_ui_snapshot
from app.services.tool_connection_wait_store import set_requirements
from tests.authz.h02_support import rows
from tests.authz.unit_scope_fixture import (
    TEST_ORG_ID,
    TEST_TENANT_ID,
    create_test_credential,
    unit_context,
)
from tests.conftest import TEST_USER_ID, TestSession
from tests.integration._seed import seed_conversation_with_agent
from tests.oauth_browser import started_by
from tests.test_tool_connection_wait_check_p9 import (
    _credential,
    _input,
    _missing,
    _reload,
    _tool,
    _wait,
)

pytestmark = pytest.mark.asyncio

OWNER = unit_context(TEST_USER_ID)
TOKEN_URL = "https://issuer.example/token"


@pytest.fixture(autouse=True)
def leader(monkeypatch: pytest.MonkeyPatch) -> None:
    async def healthy() -> bool:
        return True

    async def woken(_conversation_id: UUID) -> None:
        return None

    monkeypatch.setattr(job, "scheduler_leader_is_healthy", healthy)
    monkeypatch.setattr(job, "_last_tenant", None)
    monkeypatch.setattr(worker, "dispatch_next_for_conversation", woken)


async def _oauth_server(db: AsyncSession, conversation_id: UUID) -> tuple[McpServer, Credential]:
    """A required per-user OAuth MCP server bound to the caller's expired token."""
    conversation = await db.get_one(Conversation, conversation_id)
    server = McpServer(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        name="calendar",
        transport="streamable_http",
        url="https://mcp.example.test",
        credential_mode="per_user",
        credential_definition_key="mcp_oauth2",
    )
    db.add(server)
    await db.flush()
    mcp_tool = McpTool(server_id=server.id, name="calendar-tool", input_schema={})
    db.add(mcp_tool)
    credential = Credential(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        scope="personal",
        definition_key="mcp_oauth2",
        name="Calendar",
        data_encrypted="x",
        key_id="k1",
    )
    db.add(credential)
    await db.flush()
    await tenant_encryption.seal(
        credential,
        {
            "access_token": "old",
            "refresh_token": "refresh-1",
            "expires_at": time.time() - 100,
            "access_token_url": TOKEN_URL,
            "client_id": "cid",
            "authentication": "none",
        },
        db=db,
    )
    db.add(
        ResourceCredentialBinding(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            resource_type="mcp_server",
            resource_id=server.id,
            credential_id=credential.id,
        )
    )
    db.add(AgentMcpToolLink(agent_id=conversation.agent_id, mcp_tool_id=mcp_tool.id, required=True))
    await db.commit()
    return server, credential


def _provider_down(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    calls: list[str] = []

    async def refresh(credentials: dict[str, Any]) -> dict[str, Any]:
        calls.append(str(credentials.get("refresh_token")))
        request = httpx.Request("POST", TOKEN_URL)
        raise httpx.HTTPStatusError(
            "503 from provider", request=request, response=httpx.Response(503, request=request)
        )

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", refresh)
    return calls


def _expired(server: McpServer, credential: Credential) -> dict[str, Any]:
    item = requirements.from_mcp_auth(
        server_id=server.id,
        server_name=server.name,
        credential_id=credential.id,
        credential_user_id=TEST_USER_ID,
        definition_key="mcp_oauth2",
        requester_user_id=TEST_USER_ID,
        tool_names=["calendar-tool"],
    )
    assert item is not None
    return item


async def _due_again(db: AsyncSession, wait: ToolConnectionWait) -> None:
    row = await _reload(db, wait)
    row.available_at = utc_now_naive() - timedelta(seconds=1)
    await db.commit()


async def test_provider_trouble_three_times_returns_the_wait_with_check_unavailable(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A19c."""
    calls = _provider_down(monkeypatch)
    conversation_id = await seed_conversation_with_agent()
    server, credential = await _oauth_server(db, conversation_id)
    wait = await _wait(db, conversation_id, [_expired(server, credential)], status="verifying")

    await job.check_due_tool_connection_waits()
    first = await _reload(db, wait)
    assert (first.status, first.transient_streak, first.last_outcome) == ("verifying", 1, None)
    assert first.available_at > utc_now_naive() + timedelta(seconds=20)
    for _ in range(2):
        await _due_again(db, wait)
        await job.check_due_tool_connection_waits()

    done = await _reload(db, wait)
    assert (done.status, done.last_outcome, done.transient_streak) == (
        "waiting",
        "check_unavailable",
        3,
    )
    assert len(calls) == 3
    assert (await db.get_one(Credential, credential.id, populate_existing=True)).status == "active"
    response = await client.get(
        f"/api/conversations/{conversation_id}/tool-connection-waits/{wait.id}"
    )
    assert response.json()["last_outcome"] == "check_unavailable"


async def _failed_run(db: AsyncSession, conversation_id: UUID) -> UUID:
    conversation = await db.get_one(Conversation, conversation_id)
    run = await conversation_run_service.create_run(
        db,
        conversation_id=conversation_id,
        agent_id=conversation.agent_id,  # type: ignore[arg-type]
        context=OWNER,
        source="chat",
        input_preview="x",
    )
    await conversation_run_service.transition_run(db, run, "failed")
    await db.commit()
    return run.id


async def _snapshot_outcomes(conversation_id: UUID) -> dict[str, str | None]:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("app.agent_runtime.checkpointer.get_checkpointer", InMemorySaver)
        async with TestSession() as db:
            conversation = await db.get_one(Conversation, conversation_id)
            snapshot = await load_ag_ui_snapshot(db, conversation, OWNER)
    items = snapshot.model_dump(by_alias=True, mode="json").get("connectionWaits", [])
    return {item["waitId"]: item["lastOutcome"] for item in items}


async def test_each_way_back_to_waiting_keeps_its_own_outcome(
    client: AsyncClient, db: AsyncSession
) -> None:
    """2-A27 (server): unresolved, three transient checks and five lost submissions each
    leave their own ``last_outcome``; a later check request does not clear it."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    unresolved = await _wait(db, conversation_id, [_missing(tool)], status="verifying")
    unavailable = await _wait(
        db, conversation_id, [_missing(tool)], status="verifying", transient_streak=2
    )
    lost = await _wait(
        db,
        conversation_id,
        [_missing(tool)],
        kind="retry",
        input_id=(await _input(db, conversation_id)).id,
        source_run_id=await _failed_run(db, conversation_id),
        status="continuing",
        submit_failures=worker.SUBMIT_FAILURE_LIMIT - 1,
        lease_token=uuid4(),
        lease_until=utc_now_naive() - timedelta(seconds=1),
    )

    async def provider_trouble(*_: object, **__: object) -> worker.CheckOutcome:
        return worker.CheckOutcome(open=1, transient_only=True)

    real = worker.current_requirements
    with pytest.MonkeyPatch.context() as patch:

        async def by_wait(db: AsyncSession, context: Any, claimed: Any) -> worker.CheckOutcome:
            if claimed.id == unavailable.id:
                return await provider_trouble()
            return await real(db, context, claimed)

        patch.setattr(worker, "current_requirements", by_wait)
        await job.check_due_tool_connection_waits()

    expected = {
        unresolved.id: "unresolved",
        unavailable.id: "check_unavailable",
        lost.id: "continue_unavailable",
    }
    for wait_id, outcome in expected.items():
        body = (
            await client.get(
                f"/api/conversations/{conversation_id}/tool-connection-waits/{wait_id}"
            )
        ).json()
        assert (body["status"], body["last_outcome"]) == ("waiting", outcome)
    assert await _snapshot_outcomes(conversation_id) == {
        str(wait_id): outcome for wait_id, outcome in expected.items()
    }
    lost_row = await _reload(db, lost)
    assert (lost_row.submit_failures, lost_row.lease_token) == (worker.SUBMIT_FAILURE_LIMIT, None)

    await wait_service.request_checks_after_change(
        db, tenant_id=TEST_TENANT_ID, credential_id=None, user_id=TEST_USER_ID, org_id=TEST_ORG_ID
    )
    asked = await _reload(db, unresolved)
    assert (asked.status, asked.last_outcome) == ("verifying", "unresolved")


async def test_a_lost_submission_is_counted_when_its_lease_ran_out(db: AsyncSession) -> None:
    """2-5 claim: a ``continuing`` wait claimed again with its lease still written."""
    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    wait = await _wait(
        db,
        conversation_id,
        [_missing(tool)],
        kind="retry",
        source_run_id=await _failed_run(db, conversation_id),
        status="continuing",
        lease_token=uuid4(),
        lease_until=utc_now_naive() - timedelta(seconds=1),
    )

    [claimed] = await worker.claim_due_waits(db, TEST_TENANT_ID)

    row = await _reload(db, wait)
    assert (row.status, row.submit_failures, row.lease_token) == (
        "continuing",
        1,
        claimed.token,
    )


async def _owner(db: AsyncSession) -> UUID:
    from app.models.organization import OrganizationMember, TenantMember
    from app.models.user import User

    user = User(id=uuid4(), email=f"{uuid4().hex}@test.com", name="Owner", is_active=True)
    db.add(user)
    await db.flush()
    db.add(TenantMember(tenant_id=TEST_TENANT_ID, user_id=user.id))
    db.add(OrganizationMember(org_id=TEST_ORG_ID, tenant_id=TEST_TENANT_ID, user_id=user.id))
    await db.commit()
    return user.id


def _owner_repair(tool_id: UUID, name: str, owner: UUID, credential_id: UUID | None) -> dict:
    return requirements.requirement(
        reason="expired",
        resource_type="tool",
        resource_id=tool_id,
        resource_name=name,
        subject_user_id=owner,
        requester_user_id=TEST_USER_ID,
        connect_kind="api_key",
        credential_id=credential_id,
        tool_names=[name],
    )


@pytest.fixture
def notices(monkeypatch: pytest.MonkeyPatch) -> list[set[str]]:
    """The real owner notice writer, counted per call."""
    monkeypatch.setattr("app.authz.notification_events.async_session", TestSession)
    monkeypatch.setattr(guard_items, "OWNER_NOTIFY_TIMEOUT", 15.0)
    real = guard_items.owner_needed
    calls: list[set[str]] = []

    async def counted(items: Any, tenants: Any) -> Any:
        items = list(items)
        calls.append({str(item["credential_id"]) for item in items})
        return await real(items, tenants)

    monkeypatch.setattr(guard_items, "owner_needed", counted)
    return calls


async def _owner_wait(db: AsyncSession) -> tuple[ToolConnectionWait, UUID, Credential]:
    conversation_id = await seed_conversation_with_agent()
    owner = await _owner(db)
    shared = await _credential(db, user_id=owner, status="auth_needed")
    tool = await _tool(db, conversation_id)
    unbound = await _tool(db, conversation_id, "billing_lookup")
    wait = await _wait(
        db,
        conversation_id,
        [
            _owner_repair(tool.id, tool.name, owner, shared.id),
            _owner_repair(unbound.id, unbound.name, owner, None),
        ],
    )
    return wait, owner, shared


async def test_an_owner_repair_wait_notifies_the_owner_once(
    db: AsyncSession, notices: list[set[str]]
) -> None:
    """2-A10: one notice for the owner's account; the item without a credential (the owner
    has not bound one) gets none and keeps ``owner_notified`` false (ownerSetup)."""
    wait, owner, shared = await _owner_wait(db)

    async with TestSession() as session:
        assert await wait_service.notify_wait_owners(session, wait.id) == [str(shared.id)]
    async with TestSession() as session:
        assert await wait_service.notify_wait_owners(session, wait.id) == []

    [notice] = await rows(owner, "connection.owner_needed")
    assert (notice.target_type, notice.target_id) == ("credential", shared.id)
    stored = (await _reload(db, wait)).requirements
    assert [item["connect"]["owner_notified"] for item in stored] == [True, False]
    assert notices == [{str(shared.id)}]


async def test_owner_notices_and_check_results_on_one_wait_both_stay(
    db: AsyncSession, notices: list[set[str]], monkeypatch: pytest.MonkeyPatch
) -> None:
    """2-A20i: the check job rewrites the requirements while the notice is sent; the mark
    merges into the current requirements, and the wait's notice goes out once."""
    wait, owner, shared = await _owner_wait(db)
    conversation_id = wait.conversation_id
    added = await _tool(db, conversation_id, "calendar_lookup")
    sending = guard_items.owner_needed

    async def check_job_meanwhile(items: Any, tenants: Any) -> Any:
        async with TestSession() as other:
            row = await other.get_one(ToolConnectionWait, wait.id)
            await set_requirements(other, row, [*row.requirements, _missing(added)])
            await other.commit()
        return await sending(items, tenants)

    monkeypatch.setattr(guard_items, "owner_needed", check_job_meanwhile)
    async with TestSession() as session:
        await wait_service.notify_wait_owners(session, wait.id)
    stored = (await _reload(db, wait)).requirements
    assert [item["resource"]["name"] for item in stored] == [
        "crm_lookup",
        "billing_lookup",
        "calendar_lookup",
    ]
    assert stored[0]["connect"]["owner_notified"] is True

    row = await _reload(db, wait)
    fresh = [dict(item) for item in row.requirements]
    fresh[0] = {**fresh[0], "connect": {**fresh[0]["connect"], "owner_notified": False}}
    await set_requirements(db, row, fresh)
    await db.commit()
    async with TestSession() as session:
        assert await wait_service.notify_wait_owners(session, wait.id) == [str(shared.id)]
    assert notices == [{str(shared.id)}]
    assert (await _reload(db, wait)).requirements[0]["connect"]["owner_notified"] is True
    del owner


async def test_a_check_result_keeps_the_owner_notice_mark(db: AsyncSession) -> None:
    """2-A20i: the finish writes the requirements it found with the marks already stored."""
    wait, owner, shared = await _owner_wait(db)
    row = await _reload(db, wait)
    marked = [dict(item) for item in row.requirements]
    marked[0] = {**marked[0], "connect": {**marked[0]["connect"], "owner_notified": True}}
    await set_requirements(db, row, marked)
    row.status = "verifying"
    await db.commit()
    [claimed] = await worker.claim_due_waits(db, TEST_TENANT_ID)
    found = [dict(item) for item in claimed.requirements]
    found[0] = {**found[0], "connect": {**found[0]["connect"], "owner_notified": False}}

    async with TestSession() as session:
        await worker.finish_check(session, claimed, worker.CheckOutcome(tuple(found), 2))

    done = await _reload(db, wait)
    assert done.status == "waiting"
    assert [item["connect"]["owner_notified"] for item in done.requirements] == [True, False]
    del owner, shared


async def test_the_oauth_callback_asks_for_a_check_after_its_commit(
    client: AsyncClient, db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """D6: the callback's session stays bound to the company and user after its commit."""

    conversation_id = await seed_conversation_with_agent()
    tool = await _tool(db, conversation_id)
    mine = await _wait(db, conversation_id, [_missing(tool)])
    credential = await create_test_credential(
        db,
        CredentialCreation(
            definition_key="mcp_oauth2",
            name="Atlassian",
            data={"access_token_url": TOKEN_URL, "client_id": "cid", "authentication": "none"},
        ),
        OWNER,
    )
    state = "state-p9"
    db.add(
        CredentialOAuthState(
            state_hash=hashlib.sha256(state.encode()).hexdigest(),
            credential_id=credential.id,
            user_id=TEST_USER_ID,
            redirect_uri="http://test/api/oauth2-credential/callback",
            code_verifier="verifier",
            origin="credential",
            expires_at=datetime.now(UTC).replace(tzinfo=None) + timedelta(minutes=10),
        )
    )
    await db.commit()

    async def tokens(_data: dict[str, Any]) -> dict[str, Any]:
        return {"access_token": "fresh", "refresh_token": "r", "expires_at": 9999999999.0}

    monkeypatch.setattr(registry.require("mcp_oauth2"), "pre_authentication", tokens)
    started_by(client, state)
    response = await client.get(
        "/api/oauth2-credential/callback", params={"code": "c", "state": state}
    )

    assert response.status_code == 200
    asked = await _reload(db, mine)
    assert (asked.status, asked.check_seq) == ("verifying", 1)


@pytest.mark.parametrize(
    ("definition_key", "values", "connect_kind"),
    [
        ("http_bearer", {"token": "refused"}, "api_key"),
        ("mcp_secret", {"secret": "refused"}, "api_key"),
    ],
)
async def test_a_refused_mcp_key_stays_a_key_card_after_the_check(
    client: AsyncClient,
    db: AsyncSession,
    definition_key: str,
    values: dict[str, Any],
    connect_kind: str,
) -> None:
    """2-5, the card table (expiredKey): a bound MCP key the provider refused (``auth_needed``)
    is still unresolved at the check, and the requirement the check keeps tells the card to
    register the key again, not to sign in."""
    conversation_id = await seed_conversation_with_agent()
    conversation = await db.get_one(Conversation, conversation_id)
    server = McpServer(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        name="search",
        transport="streamable_http",
        url="https://mcp.example.test",
        credential_mode="per_user",
        credential_definition_key=definition_key,
    )
    db.add(server)
    await db.flush()
    mcp_tool = McpTool(server_id=server.id, name="search-tool", input_schema={})
    db.add(mcp_tool)
    credential = Credential(
        user_id=TEST_USER_ID,
        org_id=TEST_ORG_ID,
        tenant_id=TEST_TENANT_ID,
        scope="personal",
        definition_key=definition_key,
        name="Search key",
        data_encrypted="x",
        key_id="k1",
        status="auth_needed",
    )
    db.add(credential)
    await db.flush()
    await tenant_encryption.seal(credential, values, db=db)
    db.add(
        ResourceCredentialBinding(
            org_id=TEST_ORG_ID,
            tenant_id=TEST_TENANT_ID,
            user_id=TEST_USER_ID,
            resource_type="mcp_server",
            resource_id=server.id,
            credential_id=credential.id,
        )
    )
    db.add(AgentMcpToolLink(agent_id=conversation.agent_id, mcp_tool_id=mcp_tool.id, required=True))
    await db.commit()
    refused = requirements.requirement(
        reason="expired",
        resource_type="mcp_server",
        resource_id=server.id,
        resource_name=server.name,
        subject_user_id=TEST_USER_ID,
        requester_user_id=TEST_USER_ID,
        connect_kind="api_key",
        tool_names=["search-tool"],
        credential_id=credential.id,
        definition_key=definition_key,
    )
    wait = await _wait(db, conversation_id, [refused], status="verifying")

    await job.check_due_tool_connection_waits()

    checked = await _reload(db, wait)
    assert (checked.status, checked.last_outcome) == ("waiting", "unresolved")
    (item,) = checked.requirements
    assert (item["reason"], item["connect"]["kind"]) == ("expired", connect_kind)
    body = (
        await client.get(f"/api/conversations/{conversation_id}/tool-connection-waits/{wait.id}")
    ).json()
    assert [entry["connect"]["kind"] for entry in body["requirements"]] == [connect_kind]
