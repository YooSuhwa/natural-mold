"""A room actor's frozen tool handle stops working as soon as its connection changes."""

import time
from dataclasses import replace
from datetime import timedelta
from typing import Any
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime import room_resource_connections
from app.agent_runtime.room_resource_connections import (
    RoomToolConnection,
    capture_room_tool_connection,
    recheck_resource_connections,
)
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_input, room_context_for_run
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.chat_recovery.identity import RUNTIME_DIGEST_VERSION
from app.config import settings
from app.credentials import tenant_encryption
from app.credentials.oauth_refresh import resolve_oauth_credential
from app.credentials.registry import registry
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.conversation_run import ConversationRun, utc_now_naive
from app.models.credential import Credential
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.room_work_execution import RoomDelivery
from app.models.tool import AgentToolLink
from app.services import conversation_run_recovery as recovery
from app.services.authorized_runtime import prepare_authorized_runtime
from app.services.conversation_run_fence import claim_run_owner
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_task_registry import RunTaskRegistry
from app.services.room_work import admit_room_request
from tests.authz.d04_support import add_tool, allow
from tests.authz.e01_support import THIRD_USER_ID, add_member
from tests.authz.f05_support import (
    CALLER,
    OWNER,
    bind,
    enforce,
    identity,
    loaded,
    per_user_server,
    per_user_tool,
    secret,
)
from tests.authz.p14_mock_gmail import (
    DEFINITION,
    gmail_credential,
    gmail_values,
    old_release_reconnect,
)
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_work
from tests.rooms.room_execution_fixture import ExecutionRows, seed_unit_room_execution


async def _capture(
    db: AsyncSession, rows: ExecutionRows, account: UUID, *rights: tuple[str, str, str]
) -> tuple[RuntimeAccessPlan, RoomToolConnection]:
    db.add(
        ResourceGrant(
            tenant_id=rows.actor.tenant_id,
            org_id=rows.actor.org_id,
            resource_type="agent",
            resource_id=rows.agent.id,
            relation="consumer",
            principal_type="user",
            principal_id=CALLER,
        )
    )
    await db.commit()
    service = enforce(
        (f"user:{CALLER}", "can_view", f"room:{rows.room.id}"),
        (f"user:{CALLER}", "can_request", f"room:{rows.room.id}"),
        (f"user:{CALLER}", "can_run", f"agent:{rows.agent.id}"),
        (f"user:{account}", "can_use", f"llm_model:{rows.agent.model_id}"),
        *rights,
    )
    scope = await room_context_for_run(db, rows.run.id, actor=rows.actor, authz=service)
    runtime = await prepare_authorized_runtime(
        await loaded(db, rows.agent),
        path="chat",
        context=scope,
        db=db,
        identity=identity(rows.agent),
        authz=service,
    )
    [config] = runtime.tools_config
    return runtime.plan, capture_room_tool_connection(config)


@pytest.mark.parametrize(("mode", "account"), [("fixed", OWNER), ("per_user", CALLER)])
async def test_room_handle_pins_the_correct_accounts_binding(
    db: AsyncSession, mode: str, account: UUID
) -> None:
    rows = await seed_unit_room_execution(db, agent_owner_id=OWNER, identity_mode=mode)
    tool = await per_user_tool(db, rows.agent)
    credentials = {}
    for owner in (OWNER, CALLER):
        credential = await secret(db, owner, f"synthetic-{owner}")
        await bind(db, owner, "tool", tool.id, credential)
        credentials[owner] = credential.id
    plan, handle = await _capture(
        db, rows, account, (f"user:{CALLER}", "can_use", f"tool:{tool.id}")
    )
    assert handle.credential_id == credentials[account]
    statements: list[str] = []

    def capture(statement: str, **_: object) -> None:
        statements.append(statement.lower())

    connection = (await db.connection()).sync_connection
    assert connection is not None
    engine = connection.engine
    event.listen(engine, "before_cursor_execute", capture, named=True)
    try:
        await recheck_resource_connections(db, plan, (handle,), (), ())
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert any("resource_credential_bindings" in stmt for stmt in statements)
    assert all("data_encrypted" not in stmt for stmt in statements)

    new = await secret(db, account, "replacement")
    binding = await db.scalar(
        select(ResourceCredentialBinding).where(
            ResourceCredentialBinding.resource_id == tool.id,
            ResourceCredentialBinding.user_id == account,
        )
    )
    assert binding is not None
    binding.credential_id = new.id
    await db.commit()
    with pytest.raises(AppError) as revoked:
        await recheck_resource_connections(db, plan, (handle,), (), ())
    assert revoked.value.status == 404


async def test_room_mcp_handle_rechecks_review_and_registration(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, agent_owner_id=OWNER, identity_mode="per_user")
    server: McpServer = await per_user_server(db, rows.agent)
    tool = await db.scalar(select(McpTool).where(McpTool.server_id == server.id))
    assert tool is not None
    credential = await secret(db, CALLER, "synthetic-mcp")
    await bind(db, CALLER, "mcp_server", server.id, credential)
    plan, handle = await _capture(
        db, rows, CALLER, (f"user:{CALLER}", "can_invoke", f"mcp_tool:{tool.id}")
    )
    assert handle.mcp_tool_id == tool.id
    assert handle.resource_id == server.id
    await recheck_resource_connections(db, plan, (handle,), (), ())
    server.registration_state = "pending"
    await db.commit()
    with pytest.raises(AppError) as disabled:
        await recheck_resource_connections(db, plan, (handle,), (), ())
    assert disabled.value.status == 404
    server.registration_state = "approved"
    tool.review_state = "rejected"
    await db.commit()
    with pytest.raises(AppError) as rejected:
        await recheck_resource_connections(db, plan, (handle,), (), ())
    assert rejected.value.status == 404


async def test_room_shared_key_rotation_invalidates_its_frozen_handle(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db, agent_owner_id=OWNER)
    tool = await add_tool(db, owner=OWNER)
    credential = await secret(db, OWNER, "synthetic-before")
    tool.credential_id = credential.id
    db.add(AgentToolLink(agent_id=rows.agent.id, tool_id=tool.id))
    await db.commit()
    plan, handle = await _capture(db, rows, OWNER)
    assert handle.credential_id == credential.id
    assert handle.credential_mode == "shared"
    await recheck_resource_connections(db, plan, (handle,), (), ())

    from app.credentials import tenant_encryption

    await tenant_encryption.seal(credential, {"token": "synthetic-after"}, db=db)
    await db.commit()
    with pytest.raises(AppError) as rotated:
        await recheck_resource_connections(db, plan, (handle,), (), ())
    assert rotated.value.status == 404


async def test_room_rechecks_delegated_credential_grant_with_its_binding_intact(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = await seed_unit_room_execution(db, agent_owner_id=OWNER, identity_mode="per_user")
    await add_member(db, THIRD_USER_ID)
    tool = await per_user_tool(db, rows.agent)
    delegated = await secret(db, THIRD_USER_ID, "synthetic-delegated")
    await bind(db, CALLER, "tool", tool.id, delegated)
    tool_grant = (f"user:{CALLER}", "can_use", f"tool:{tool.id}")
    key_grant = (f"user:{CALLER}", "can_use", f"credential:{delegated.id}")
    plan, handle = await _capture(db, rows, CALLER, tool_grant, key_grant)
    monkeypatch.setattr(room_resource_connections, "current_authz", lambda: enforce(key_grant))
    await recheck_resource_connections(db, plan, (handle,), (), ())
    monkeypatch.setattr(room_resource_connections, "current_authz", enforce)
    with pytest.raises(AppError) as revoked:
        await recheck_resource_connections(db, plan, (handle,), (), ())
    assert revoked.value.status == 404


async def _oauth_room_handle(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> tuple[RuntimeAccessPlan, RoomToolConnection, Credential]:
    """A room run's handle on a shared OAuth tool whose access token has expired. Each
    refresh gives a new token that is about to expire again."""
    rows = await seed_unit_room_execution(db, agent_owner_id=OWNER)
    tool = await add_tool(db, owner=OWNER)
    credential = await gmail_credential(db, OWNER, "expired-token", expires_in=-60)
    tool.credential_id = credential.id
    db.add(AgentToolLink(agent_id=rows.agent.id, tool_id=tool.id))
    await db.commit()
    calls: list[str] = []

    async def refresh(_values: dict[str, Any]) -> dict[str, Any]:
        calls.append("refresh")
        return {"access_token": f"fresh-token-{len(calls)}", "expires_at": time.time() + 1}

    monkeypatch.setattr(registry.require(DEFINITION), "pre_authentication", refresh)
    plan, handle = await _capture(db, rows, OWNER)
    assert calls == ["refresh"]
    return plan, handle, credential


async def _refresh_elsewhere(credential_id: UUID) -> str:
    """Another run's pre-run refresh of the same credential (3-5); the new access token."""
    async with TestSession() as other:
        row = await other.get(Credential, credential_id)
        assert row is not None
        refreshed = await resolve_oauth_credential(other, row)
        assert refreshed.values is not None
        return refreshed.values["access_token"]


async def test_another_runs_token_refresh_keeps_the_room_handle(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Refreshing the token keeps the account and the connection, so the room run that
    pinned the connection goes on, however many refreshes happen meanwhile."""
    plan, handle, credential = await _oauth_room_handle(db, monkeypatch)
    await recheck_resource_connections(db, plan, (handle,), (), ())

    assert await _refresh_elsewhere(credential.id) == "fresh-token-2"
    await recheck_resource_connections(db, plan, (handle,), (), ())
    assert await _refresh_elsewhere(credential.id) == "fresh-token-3"
    await recheck_resource_connections(db, plan, (handle,), (), ())


@pytest.mark.parametrize("change", ["reconnect", "auth_needed", "previous-release-reconnect"])
async def test_a_connection_change_after_a_refresh_still_ends_the_room_handle(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, change: str
) -> None:
    """Reconnecting (new values, maybe another account) or a status change after a
    refresh still stops the frozen handle, also when the previous release writes the
    reconnect (rolling deploy, rollback) without knowing the revision column."""
    plan, handle, credential = await _oauth_room_handle(db, monkeypatch)
    assert await _refresh_elsewhere(credential.id) == "fresh-token-2"
    if change == "previous-release-reconnect":
        await old_release_reconnect(TestSession, credential.id, "other-account-token")
        with pytest.raises(AppError) as reconnected:
            await recheck_resource_connections(db, plan, (handle,), (), ())
        assert reconnected.value.status == 404
        return
    async with TestSession() as other:
        row = await other.get(Credential, credential.id)
        assert row is not None
        if change == "reconnect":
            await tenant_encryption.seal(row, gmail_values("other-account-token"), db=other)
        else:
            row.status = "auth_needed"
        await other.commit()

    with pytest.raises(AppError) as changed:
        await recheck_resource_connections(db, plan, (handle,), (), ())
    assert changed.value.status == 404


async def test_a_handle_the_previous_release_pinned_after_a_refresh_still_matches(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Rolling deploy or rollback: after this release refreshed the token, the previous
    release pins the connection by ``updated_at``. That pin matches here too, so the room
    run goes on instead of stopping for nothing."""
    plan, handle, credential = await _oauth_room_handle(db, monkeypatch)
    assert await _refresh_elsewhere(credential.id) == "fresh-token-2"
    async with TestSession() as other:
        row = await other.get_one(Credential, credential.id)
        previous = replace(handle, revision=row.updated_at.isoformat())

    await recheck_resource_connections(db, plan, (previous,), (), ())


async def _lost_room_run(db: AsyncSession) -> tuple[ConversationRun, Credential]:
    """A Room run whose worker died. Its agent requires a tool whose token has expired."""
    work = await make_direct_work(db)
    [agent] = work.agents
    tool = await add_tool(db, owner=work.actor.user_id)
    credential = await gmail_credential(db, work.actor.user_id, "expired-token", expires_in=-60)
    tool.credential_id = credential.id
    db.add(AgentToolLink(agent_id=agent.id, tool_id=tool.id, required=True))
    await db.commit()
    await bind_request_authz(
        direct_work_authz(
            work.room,
            work.agents,
            extra=allow(("can_use", f"llm_model:{agent.model_id}"), ("can_use", f"tool:{tool.id}")),
        )
    )
    request = await admit_room_request(
        db, work.actor, message_id=work.message.id, agent_ids=[agent.id]
    )
    delivery = await db.scalar(select(RoomDelivery).where(RoomDelivery.request_id == request.id))
    assert delivery and delivery.input_id and delivery.conversation_id
    await db.commit()
    intake = await room_context_for_input(db, delivery.input_id)
    claimed = await claim_next_input(db, conversation_id=delivery.conversation_id, context=intake)
    assert claimed is not None
    claimed.run.status = "running"
    claim_run_owner(claimed.run, "lost-worker")
    claimed.run.heartbeat_at = utc_now_naive() - timedelta(hours=1)
    await db.commit()
    return claimed.run, credential


async def _sweep(run_id: UUID) -> None:
    await recovery.recover_stale_chat_runs(
        session_factory=TestSession,
        company_session=lambda _scope: TestSession(),
        registry=RunTaskRegistry(worker_instance_id="replacement"),
        stale_before=utc_now_naive() - timedelta(minutes=1),
        run_id=run_id,
    )


async def test_a_room_run_whose_connection_was_taken_away_ends_without_the_right_to_go_on(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    run, credential = await _lost_room_run(db)
    credential.status = "revoked"
    await db.commit()
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)

    await _sweep(run.id)

    await db.refresh(run)
    assert (run.status, run.error_code) == ("failed", "recovery_authority_revoked")


@pytest.mark.parametrize("version", [1, 2])
async def test_a_room_takeover_reads_an_expired_token_as_stored(
    db: AsyncSession, monkeypatch: pytest.MonkeyPatch, version: int
) -> None:
    """A Room run's takeover does not refresh the expired token, whatever its pin version.
    A refused refresh would leave the connection ``auth_needed``, and the room guard would
    then refuse the next model call (``room_not_found``) without a card, even when the run
    never calls the tool. The connection stays ``active`` and the tool's own 401 handling
    answers a call, as a takeover did before."""
    lost, credential = await _lost_room_run(db)
    run_id = lost.id
    if version == 2:
        lost.metadata_json = {**(lost.metadata_json or {}), RUNTIME_DIGEST_VERSION: 2}
        await db.commit()
    calls: list[str] = []

    async def refuse(_values: dict[str, Any]) -> dict[str, Any]:
        calls.append("refresh")
        raise ValueError("invalid_grant")

    monkeypatch.setattr(registry.require(DEFINITION), "pre_authentication", refuse)
    monkeypatch.setattr(settings, "tool_connection_card_enabled", True)
    monkeypatch.setattr(settings, "chat_run_recovery_enabled", True)
    monkeypatch.setattr(recovery, "start_conversation_run", AsyncMock())
    tokens: list[str] = []
    resolve = recovery.resolve_agent_context

    async def observed(*args: Any, **kwargs: Any) -> Any:
        cfg = await resolve(*args, **kwargs)
        [entry] = cfg.tools_config
        tokens.append(entry["credentials"]["access_token"])
        return cfg

    monkeypatch.setattr(recovery, "resolve_agent_context", observed)

    await _sweep(run_id)

    run = await db.get_one(ConversationRun, run_id, populate_existing=True)
    assert run.error_code != "recovery_authority_revoked"
    assert tokens == ["expired-token"]
    assert calls == []
    async with TestSession() as other:
        assert (await other.get_one(Credential, credential.id)).status == "active"
