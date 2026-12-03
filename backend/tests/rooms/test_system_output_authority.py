"""Review both sides of the I/O gaps in Room result and file publication."""

import ast
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.runtime import get_authz
from app.config import settings
from app.models.authz import ResourceGrant
from app.models.room_journal import RoomCommandReceipt, RoomEvent
from app.services import room_file_objects
from app.services.room_file_publications import register_file
from app.services.room_membership import confirm_room_members, reconcile_room_members
from app.storage.object_store import LocalObjectStore
from tests.authz.d04_support import OTHER_USER_ID, allow
from tests.authz.unit_scope_fixture import unit_context
from tests.rooms.direct_work_fixture import direct_work_authz, make_direct_work
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.test_room_file_publications import _authorize_client

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "scripts"))

from rooms_contract.system_scan import named_calls, scope_nodes, source_function  # noqa: E402

APP = ROOT / "backend/app"


def _stages(body: list[ast.stmt], expected: tuple[str, ...]) -> list[str]:
    """Read only awaited calls in this function, preserving their source order."""
    ordered = sorted(
        (node for node in scope_nodes(body) if isinstance(node, ast.Await)),
        key=lambda node: (node.lineno, node.col_offset),
    )
    names = []
    for node in ordered:
        value = node.value
        if not isinstance(value, ast.Call):
            continue
        if isinstance(value.func, ast.Attribute):
            name = value.func.attr
        elif isinstance(value.func, ast.Name):
            name = value.func.id
        else:
            continue
        if name in expected:
            names.append(name)
    return names


@pytest.mark.parametrize(
    ("owner", "expected", "check"),
    [
        (
            "services.room_result_recovery.recover_room_result",
            (
                "_authorized",
                "checked_message_text",
                "lock_room_command",
                "_authorized",
                "recheck_room_policy",
                "append_event",
            ),
            "_authorized",
        ),
        (
            "services.room_file_materials.read_assignment_file",
            ("recheck_room_execution", "file_content", "recheck_room_execution"),
            "recheck_room_execution",
        ),
        (
            "services.room_file_publications.file_content",
            (
                "access_file_room",
                "_published",
                "inspect_stored_file",
                "access_file_room",
                "_published",
            ),
            "_published",
        ),
        (
            "services.room_file_candidates.candidate_content",
            ("private_candidate", "inspect_stored_file", "private_candidate"),
            "private_candidate",
        ),
    ],
)
def test_each_authorization_is_required_on_both_sides_of_external_io(
    owner: str,
    expected: tuple[str, ...],
    check: str,
) -> None:
    body = source_function(APP, owner).body
    assert _stages(body, expected) == list(expected)
    checks = named_calls(body, check)
    assert len(checks) == 2
    for call in checks:
        original = call.func
        call.func = ast.Name(id="use_previous_decision", ctx=ast.Load())
        assert _stages(body, expected) != list(expected)
        call.func = original


@pytest.mark.parametrize(
    ("owner", "validator"),
    [
        ("services.room_file_candidates._save_candidate", "validate_locked"),
        ("services.room_file_publications._store_publication", "validate"),
    ],
)
def test_real_validator_is_handed_to_storage_and_repeated_before_publishing(
    owner: str,
    validator: str,
) -> None:
    body = source_function(APP, owner).body
    [call] = named_calls(body, "stage_file_object")
    [keyword] = [kw for kw in call.keywords if kw.arg == "before_put"]
    assert isinstance(keyword.value, ast.Name)
    assert keyword.value.id == validator
    [block] = [
        node
        for node in scope_nodes(body)
        if isinstance(node, ast.AsyncWith) and any(item.context_expr is call for item in node.items)
    ]
    # Commit of the object precedes adoption of the reference. The caller must
    # use a fresh validator result before publishing a result from this block.
    first = block.body[0]
    [second] = [node for node in ast.walk(first) if isinstance(node, ast.Await)]
    required = (validator,)
    assert _stages([first], required) == [validator]
    assert isinstance(second.value, ast.Call)
    second.value.func = ast.Name(id="cached_validation", ctx=ast.Load())
    assert _stages([first], required) == []
    stage_body = source_function(APP, "services.room_file_objects.stage_file_object").body
    order = (
        "commit",
        "before_put",
        "commit",
        "retain_staged_object",
        "_put_checked",
        "commit",
        "checked_object_bytes",
    )
    assert _stages(stage_body, order) == list(order)


@pytest.mark.parametrize(
    ("owner", "condition", "narrowed"),
    [
        (
            "agent_runtime.room_call_guard.RoomCallGuard.verify",
            "before_model",
            "before_model and first_provider_only",
        ),
        (
            "agent_runtime.lease_dispatch_permit.open_dispatch_permit",
            "kind in {'provider', 'summary'}",
            "kind == 'provider'",
        ),
    ],
)
def test_selected_file_bytes_checked_before_lock_and_revocation_checked_under_it(
    owner: str,
    condition: str,
    narrowed: str,
) -> None:
    body = source_function(APP, owner).body
    order = ("recheck_material_bytes", "acquire_execution_proof", "recheck_locked_materials")
    assert _stages(body, order) == list(order)
    for check in (order[0], order[2]):
        [call] = named_calls(body, check)
        [dispatch_branch] = [
            node
            for node in scope_nodes(body)
            if isinstance(node, ast.If)
            and ast.unparse(node.test) == condition
            and any(value is call for value in scope_nodes(node.body))
        ]
        # A summary and a fallback can each dispatch a separate physical provider call.
        dispatch_branch.test = ast.parse(narrowed, mode="eval").body
        assert not any(
            isinstance(node, ast.If)
            and ast.unparse(node.test) == condition
            and any(value is call for value in scope_nodes(node.body))
            for node in scope_nodes(body)
        )
        dispatch_branch.test = ast.parse(condition, mode="eval").body


def test_platform_file_gc_discovery_can_select_only_tenant_ids() -> None:
    body = source_function(APP, "services.room_file_objects.pending_object_tenants").body
    sources = named_calls(body, "select")
    expected = {"RoomFileObject.tenant_id", "RoomFileCandidate.tenant_id"}

    def columns() -> set[str]:
        return {ast.unparse(column) for source in sources for column in source.args}

    assert columns() == expected
    for source in sources:
        original = source.args
        # Reading a complete object at this point would cross the platform/tenant boundary.
        source.args = [ast.parse("RoomFileObject", mode="eval").body]
        assert columns() != expected
        source.args = original


def test_cancelled_storage_write_waits_for_native_io_before_releasing_lease() -> None:
    body = source_function(APP, "services.room_file_objects._put_checked").body
    [drain] = [node for node in scope_nodes(body) if isinstance(node, ast.While)]

    def waits_for_write() -> bool:
        return ast.unparse(drain.test) == "not write.done()" and any(
            isinstance(node, ast.Await) and ast.unparse(node.value) == "asyncio.shield(write)"
            for node in scope_nodes(drain.body)
        )

    assert waits_for_write()
    drain.test = ast.Constant(False)
    assert not waits_for_write()


def test_resumed_model_registers_its_receiver_before_reading_followups() -> None:
    owner = "conversation_gate.model_middleware._RoomTextProvider.awrap_model_call"
    body = source_function(APP, owner).body
    [selection] = [
        stmt
        for stmt in body
        if isinstance(stmt, ast.AsyncWith)
        and any(
            isinstance(item.context_expr, ast.Call)
            and isinstance(item.context_expr.func, ast.Name)
            and item.context_expr.func.id == "room_supplements"
            for item in stmt.items
        )
    ]
    [register] = [
        stmt
        for stmt in body
        if isinstance(stmt, ast.Expr)
        and isinstance(stmt.value, ast.Await)
        and ast.unparse(stmt.value.value) == "self._register_receiver()"
    ]
    assert body.index(register) < body.index(selection)
    # Leaving registration in this method but moving it after the dispatch loses arrivals.
    body.remove(register)
    body.insert(body.index(selection) + 1, register)
    assert body.index(register) > body.index(selection)


async def test_revoke_receipt_replay_requires_current_permission_and_original_membership(
    db: AsyncSession,
    raw_client: AsyncClient,
    raw_test_app: FastAPI,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    work = await make_direct_work(db)
    room = work.room
    manager = unit_context(OTHER_USER_ID)
    ref = f"room:{room.id}"
    principal = f"user:{manager.user_id}"

    def manager_grant() -> ResourceGrant:
        return ResourceGrant(
            tenant_id=room.tenant_id,
            org_id=room.org_id,
            resource_type="room",
            resource_id=room.id,
            relation="manager",
            principal_type="user",
            principal_id=manager.user_id,
        )

    grant = manager_grant()
    db.add(grant)
    [initial] = await seed_confirmed_membership(db, manager.user_id, room)
    full = direct_work_authz(
        room,
        (),
        extra=allow(("can_edit_room", ref))
        | {(principal, p, ref) for p in ("can_view", "can_revoke")},
    )
    viewer = direct_work_authz(room, (), extra={(principal, "can_view", ref)})
    monkeypatch.setattr(settings, "conversation_gate_room_text_enabled", True)
    monkeypatch.setattr(room_file_objects, "get_object_store", lambda: LocalObjectStore(tmp_path))
    item, _ = await register_file(
        db,
        work.actor,
        room_id=room.id,
        command_id=uuid4(),
        filename="notes.txt",
        media_type="text/plain",
        content=b"public notes",
        authz=full,
    )
    command = uuid4()
    route = f"/api/rooms/{room.id}/files/{item.id}"
    headers = {
        "X-Client-Request-Id": str(command),
        "X-CSRF-Token": _authorize_client(raw_client, manager),
    }
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: full)
    assert (await raw_client.delete(route, headers=headers)).status_code == 204
    assert (await raw_client.delete(route, headers=headers)).status_code == 204

    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: viewer)
    denied = await raw_client.delete(route, headers=headers)
    assert denied.status_code == 403
    assert denied.json()["error"]["details"]["required"] == "can_revoke"

    grant.state = "revoked"
    await db.flush()
    await reconcile_room_members(db, room, authz=full)
    await db.commit()
    await db.refresh(initial)
    assert initial.ended_at is not None
    db.add(manager_grant())
    await db.flush()
    assert await confirm_room_members(db, room, full)
    await db.commit()
    monkeypatch.setitem(raw_test_app.dependency_overrides, get_authz, lambda: full)
    new_membership = await raw_client.delete(route, headers=headers)
    assert new_membership.status_code == 409
    assert new_membership.json()["error"]["code"] == "ROOM_COMMAND_CONFLICT"
    receipt = (
        await db.scalars(select(RoomCommandReceipt).where(RoomCommandReceipt.command_id == command))
    ).one()
    assert receipt.member_period_id == initial.id
    revoked = await db.scalars(
        select(RoomEvent.id).where(RoomEvent.origin_id == item.id, RoomEvent.kind == "file.revoked")
    )
    assert len(revoked.all()) == 1
