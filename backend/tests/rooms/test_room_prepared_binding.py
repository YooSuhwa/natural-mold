"""Prepared material belongs to exactly the room attempt named by the worker target."""

import json
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.prepared_run_digest import (
    canonical_digest_bytes,
    compute_prepared_run_digest,
)
from app.agent_runtime.prepared_run_transaction import (
    RUN_NOT_MATERIALIZABLE,
    PreparedRunTransactionError,
    _binding,
)
from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.conversation_run_scope import RunConversationTarget, RunExecutionTarget
from app.authz.fake import FakeAuthz
from app.authz.org_context import OrgContext
from app.authz.room_execution_context import RoomExecutionContext
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from tests.authz import prepared_run_testkit as lease_kit
from tests.authz.prepared_materialization_testkit import inputs as preparation_inputs
from tests.rooms.room_execution_fixture import (
    next_room_attempt,
    seed_room_execution,
    seed_unit_room_execution,
)


@pytest.fixture
async def scopes(db: AsyncSession) -> tuple[RoomExecutionContext, ...]:
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    first = await seed_unit_room_execution(db)
    await db.commit()
    previous = await room_context_for_run(db, first.run.id, authz=authz)
    await db.commit()
    retry = await next_room_attempt(db, first)
    other = await seed_room_execution(db, actor=first.actor, agent=first.agent)
    await db.commit()
    current = await room_context_for_run(db, retry.run.id, authz=authz)
    sibling = await room_context_for_run(db, other.run.id, authz=authz)
    assert previous is not None and current is not None and sibling is not None
    assert previous.conversation_id == current.conversation_id
    assert previous.attempt_no + 1 == current.attempt_no
    assert sibling.room_id != current.room_id
    return current, previous, sibling


def _target(room: RoomExecutionContext) -> RunExecutionTarget:
    assert room.run_id is not None
    return RunExecutionTarget(
        room.run_id, RunConversationTarget(room.conversation_id, room.agent_id, room)
    )


def test_prepared_material_is_bound_to_its_target(
    scopes: tuple[RoomExecutionContext, ...], tmp_path: Path
) -> None:
    current, previous, sibling = scopes
    target = _target(current)
    inputs = preparation_inputs(
        tmp_path, thread_id=str(current.conversation_id), room_context=current
    )
    assert _binding(target, inputs).room_context == current
    bare = OrgContext(org_id=current.org_id, tenant_id=current.tenant_id, user_id=current.user_id)
    private_target = replace(target, conversation=replace(target.conversation, context=bare))
    for mismatched_target, mismatched_inputs in (
        (_target(sibling), inputs),
        (_target(previous), inputs),
        (target, replace(inputs, room_context=None)),
        (private_target, inputs),
        (replace(target, run_id=uuid4()), inputs),
        (replace(target, conversation=replace(target.conversation, agent_id=uuid4())), inputs),
        (
            replace(target, conversation=replace(target.conversation, conversation_id=uuid4())),
            inputs,
        ),
        (target, replace(inputs, thread_id=str(uuid4()))),
    ):
        with pytest.raises(PreparedRunTransactionError) as denied:
            _binding(mismatched_target, mismatched_inputs)
        assert denied.value.code == RUN_NOT_MATERIALIZABLE


def test_digest_pins_the_hidden_attempt_and_room_even_with_identical_outer_binding(
    scopes: tuple[RoomExecutionContext, ...],
) -> None:
    outer = lease_kit.binding()
    digests = set()
    for room in scopes:
        material = lease_kit.material(replace(outer, room_context=room))
        identity = json.loads(canonical_digest_bytes(material))["binding"]["room"]
        assert identity["room_id"] == str(room.room_id)
        assert identity["assignment_id"] == str(room.assignment_id)
        assert identity["attempt_no"] == room.attempt_no
        assert identity["run_id"] == str(room.run_id)
        digests.add(compute_prepared_run_digest(material))
    assert len(digests) == len(scopes)


def test_ordinary_prepared_run_retains_its_original_digest() -> None:
    material = lease_kit.material(lease_kit.binding())
    assert compute_prepared_run_digest(material) == (
        "021bc576395b0d73da50447c69f7d7a053f9844b8d1db58c5ddc7fc7ac6a2907"
    )
