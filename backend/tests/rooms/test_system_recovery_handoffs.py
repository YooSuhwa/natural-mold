"""A platform scan may discover work for any tenant; each handoff must use its own tenant."""

from __future__ import annotations

import importlib
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.database import SessionTenant


@pytest.mark.parametrize(
    ("module_name", "sweep_name", "dispatcher", "id_table", "actor_table", "actor_col"),
    [
        (
            "room_work_lifecycle",
            "recover_room_assignment_lifecycle",
            "reconcile_room_assignment_lifecycle",
            "room_assignments",
            None,
            None,
        ),
        (
            "room_work_recovery",
            "recover_waiting_room_assignments",
            "dispatch_room_assignment",
            "room_assignments",
            "room_requests",
            "requester_user_id",
        ),
        (
            "room_work_command_recovery",
            "recover_room_commands",
            "advance_room_work_command",
            "room_work_commands",
            "room_work_commands",
            "actor_user_id",
        ),
    ],
)
async def test_platform_reads_only_routing_ids_and_hands_each_row_to_its_tenant(
    monkeypatch: pytest.MonkeyPatch,
    module_name: str,
    sweep_name: str,
    dispatcher: str,
    id_table: str,
    actor_table: str | None,
    actor_col: str | None,
) -> None:
    module = importlib.import_module(f"app.services.{module_name}")
    # Two companies with unrelated actor IDs make using the preceding row's scope observable.
    rows = [(uuid4(), uuid4(), uuid4(), uuid4()) for _ in range(2)]
    routed = []
    scopes = []
    expected_scopes: list[SessionTenant | OrgContext]
    if actor_col is None:
        routed_rows = [(row[0], row[1]) for row in rows]
        expected_scopes = [SessionTenant(row[1]) for row in rows]
    else:
        routed_rows = rows
        expected_scopes = [
            OrgContext(tenant_id=tid, org_id=oid, user_id=uid) for _, tid, oid, uid in rows
        ]
    platform_active = False
    platform = AsyncMock(spec=AsyncSession)
    platform.execute.return_value = Mock(all=lambda: routed_rows)

    @asynccontextmanager
    async def scan(_: str) -> AsyncIterator[AsyncSession]:
        nonlocal platform_active
        platform_active = True
        try:
            yield platform
        finally:
            platform_active = False

    @asynccontextmanager
    async def tenant(scope: SessionTenant | OrgContext) -> AsyncIterator[AsyncSession]:
        session = AsyncMock(spec=AsyncSession)
        scopes.append((session, scope, platform_active))
        yield session

    async def dispatch(db: AsyncSession, item_id: UUID) -> None:
        routed.append((db, item_id, platform_active))

    monkeypatch.setattr(module, "platform_session", scan)
    monkeypatch.setattr(module, "tenant_session", tenant)
    monkeypatch.setattr(module, dispatcher, dispatch)
    await getattr(module, sweep_name)()

    platform.execute.assert_awaited_once()
    query = platform.execute.await_args.args[0]
    expected_columns = [(id_table, "id"), (id_table, "tenant_id")]
    if actor_table is not None and actor_col is not None:
        expected_columns.extend([(id_table, "org_id"), (actor_table, actor_col)])
    assert [(col.table.name, col.name) for col in query.selected_columns] == expected_columns
    assert [(scope, scanning) for _, scope, scanning in scopes] == [
        (scope, False) for scope in expected_scopes
    ]
    assert routed == [
        (session, row[0], False) for (session, _, _), row in zip(scopes, rows, strict=True)
    ]


async def test_denied_dispatch_is_settled_in_a_fresh_session_for_the_original_row_and_actor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services import room_work_recovery as recovery

    denied, next_row = [(uuid4(), uuid4(), uuid4(), uuid4()) for _ in range(2)]
    platform = AsyncMock(spec=AsyncSession)
    platform.execute.return_value = Mock(all=lambda: [denied, next_row])
    sessions: list[AsyncMock] = []
    scopes: list[OrgContext] = []
    transactions = []
    error = RuntimeError("assignment was revoked before dispatch")

    @asynccontextmanager
    async def scan(_: str) -> AsyncIterator[AsyncSession]:
        yield platform

    @asynccontextmanager
    async def tenant(context: OrgContext) -> AsyncIterator[AsyncSession]:
        session = AsyncMock(spec=AsyncSession)
        sessions.append(session)
        scopes.append(context)
        try:
            yield session
        except RuntimeError:
            transactions.append("rollback")
            raise

    async def dispatch(db: AsyncSession, assignment_id: UUID) -> None:
        transactions.append((db, assignment_id))
        if assignment_id == denied[0]:
            raise error

    settle = AsyncMock(return_value=True)
    monkeypatch.setattr(recovery, "platform_session", scan)
    monkeypatch.setattr(recovery, "tenant_session", tenant)
    monkeypatch.setattr(recovery, "dispatch_room_assignment", dispatch)
    monkeypatch.setattr(recovery, "settle_queued_dispatch_denial", settle)
    await recovery.recover_waiting_room_assignments()

    expected = [OrgContext(tenant_id=t, org_id=o, user_id=u) for _, t, o, u in (denied, next_row)]
    assert scopes == [expected[0], expected[0], expected[1]]
    assert transactions == [(sessions[0], denied[0]), "rollback", (sessions[2], next_row[0])]
    settle.assert_awaited_once_with(sessions[1], expected[0], denied[0], error)
    sessions[0].commit.assert_not_awaited()
    sessions[1].commit.assert_awaited_once()
    sessions[2].commit.assert_awaited_once()
