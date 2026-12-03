"""A conversation lock carries exactly one private or room assignment authority."""

from uuid import UUID

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.conversation_scope import lock_private_conversation
from app.authz.execution_lock_cursor import ExecutionProofError, LockClass
from app.authz.fake import FakeAuthz
from app.authz.organization_execution_gateway import (
    acquire_execution_proof,
    extend_proof_conversation,
    lock_room_command,
)
from app.authz.room_execution_scope import room_context_for_run
from app.authz.service import AuthzService
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.agent import Agent
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.organization import Tenant
from tests.authz.execution_gateway_testkit import GatewayGraph, seed_graph
from tests.rooms.room_execution_fixture import (
    next_room_attempt,
    seed_room_execution,
    seed_unit_room_execution,
)


async def _conversation(db: AsyncSession, conversation_id: UUID) -> Conversation:
    row = await db.get(Conversation, conversation_id)
    assert row is not None
    return row


async def test_private_proof_never_covers_persisted_or_transaction_owned_room(
    db: AsyncSession,
) -> None:
    graph = await seed_graph(db)
    visible_id, hidden_id = graph.conversation_ids
    hidden = await _conversation(db, hidden_id)
    hidden.source = ROOM_SOURCE
    await db.commit()

    proof = await acquire_execution_proof(
        db, graph.context, root_agent_id=graph.agent_id, conversation_ids=(visible_id, hidden_id)
    )
    assert proof.conversation_ids == (visible_id,)
    assert not proof.cursor.holds(LockClass.CONVERSATION, hidden_id)
    with pytest.raises(AppError) as denied:
        await lock_private_conversation(db, hidden_id, graph.context)
    assert denied.value.status == 404
    assert (await lock_private_conversation(db, visible_id, graph.context)).id == visible_id

    owned = Conversation(
        tenant_id=graph.context.tenant_id,
        org_id=graph.context.org_id,
        user_id=graph.context.user_id,
        agent_id=graph.agent_id,
        source=ROOM_SOURCE,
        agent_name_snapshot=hidden.agent_name_snapshot,
        last_activity_at=hidden.last_activity_at,
    )
    db.add(owned)
    await db.flush()
    assert await extend_proof_conversation(db, proof, graph.context, owned.id) is None
    assert not proof.covers_conversation(owned.id)


async def _enable_rooms(db: AsyncSession, graph: GatewayGraph) -> Agent:
    company = await db.get(Tenant, graph.context.tenant_id)
    agent = await db.get(Agent, graph.agent_id)
    assert company is not None and agent is not None
    company.settings = with_feature(company.settings, PROJECTS_ROOMS, True)
    await db.flush()
    return agent


async def test_room_proof_rejects_personal_and_other_assignments(
    db: AsyncSession,
) -> None:
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    graph = await seed_graph(db, conversations=1)
    agent = await _enable_rooms(db, graph)
    first = await seed_room_execution(db, actor=graph.context, agent=agent)
    second = await seed_room_execution(db, actor=graph.context, agent=agent)
    first_id = first.conversation.id
    second_id = second.conversation.id
    await db.commit()
    ctx = await room_context_for_run(db, first.run.id, actor=graph.context, authz=authz)
    sibling = await room_context_for_run(db, second.run.id, actor=graph.context, authz=authz)
    await db.commit()

    proof = await acquire_execution_proof(
        db, ctx, root_agent_id=graph.agent_id, conversation_ids=(first_id,)
    )
    assert proof.conversation_ids == (first_id,)
    assert (await lock_private_conversation(db, first_id, ctx)).id == first_id
    for wrong_scope in (graph.context, sibling):
        with pytest.raises(ExecutionProofError):
            await acquire_execution_proof(db, wrong_scope)
        with pytest.raises(AppError) as denied:
            await lock_private_conversation(db, first_id, wrong_scope)
        assert denied.value.status == 404
    assert (await lock_private_conversation(db, first_id, ctx)).id == first_id

    await db.commit()
    with pytest.raises(AppError) as personal:
        await acquire_execution_proof(
            db, ctx, root_agent_id=graph.agent_id, conversation_ids=graph.conversation_ids
        )
    assert personal.value.status == 404
    await db.rollback()
    with pytest.raises(AppError) as foreign_assignment:
        await acquire_execution_proof(
            db, ctx, root_agent_id=graph.agent_id, conversation_ids=(second_id,)
        )
    assert foreign_assignment.value.status == 404
    await db.rollback()
    assert ctx.run_id is not None
    ctx = await room_context_for_run(db, ctx.run_id, authz=authz)
    room = await lock_room_command(db, graph.context, ctx.room_id)
    assert room.id == ctx.room_id
    with pytest.raises(ExecutionProofError):
        await acquire_execution_proof(db, sibling)
    with pytest.raises(ExecutionProofError):
        await acquire_execution_proof(db, graph.context)
    bound = await acquire_execution_proof(db, ctx)
    assert bound.cursor.holds(LockClass.ROOM, ctx.room_id)
    assert bound.covers_conversation(first_id)


async def test_later_attempt_on_same_conversation_needs_a_new_proof(db: AsyncSession) -> None:
    authz = await bind_request_authz(AuthzService(FakeAuthz(), mode="legacy"))
    original = await seed_unit_room_execution(db)
    await db.commit()
    old = await room_context_for_run(db, original.run.id, authz=authz)
    await db.commit()

    current = await next_room_attempt(db, original)
    await db.commit()
    new = await room_context_for_run(db, current.run.id, authz=authz)
    assert old.conversation_id == new.conversation_id
    assert old.binding_id == new.binding_id
    assert old.assignment_id != new.assignment_id and old.run_id != new.run_id
    await db.commit()

    with pytest.raises(AppError) as stale:
        await acquire_execution_proof(db, old)
    assert stale.value.status == 404
    await db.rollback()
    proof = await acquire_execution_proof(db, new)
    assert proof.covers_conversation(old.conversation_id)
    with pytest.raises(ExecutionProofError):
        await acquire_execution_proof(db, old)
    with pytest.raises(AppError) as held:
        await lock_private_conversation(db, old.conversation_id, old)
    assert held.value.status == 404
