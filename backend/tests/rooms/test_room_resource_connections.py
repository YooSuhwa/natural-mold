"""A room actor's frozen tool handle stops working as soon as its connection changes."""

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
from app.authz.room_execution_scope import room_context_for_run
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.exceptions import AppError
from app.models.authz import ResourceGrant
from app.models.mcp_server import McpServer
from app.models.mcp_tool import McpTool
from app.models.resource_credential_binding import ResourceCredentialBinding
from app.models.tool import AgentToolLink
from app.services.authorized_runtime import prepare_authorized_runtime
from tests.authz.d04_support import add_tool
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
    await db.flush()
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
