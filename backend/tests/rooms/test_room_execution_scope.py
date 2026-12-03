"""Only the exact current attempt can open its room conversation at a system entry point."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_scope import resolve_conversation_actor
from app.authz.fake import FakeAuthz
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_execution_scope import (
    recheck_room_execution,
    recheck_room_execution_locked,
    room_context_for_approval,
    room_context_for_assignment,
    room_context_for_input,
    room_context_for_run,
    room_execution_preflight_current,
)
from app.authz.service import AuthzService
from app.config import settings
from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.authz import AuthzRevocation, ResourceGrant
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.organization import Organization, Tenant
from app.services.room_work_budget import RoomBudgetExceeded
from tests.authz.d04_support import OTHER_ORG_ID, OTHER_USER_ID, Unavailable, allow
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TEST_USER_ID
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_execution_fixture import (
    ExecutionRows,
    next_room_attempt,
    seed_unit_room_execution,
)


@pytest.fixture
async def rows(db: AsyncSession) -> ExecutionRows:
    return await seed_unit_room_execution(db)


def enforced(rows: ExecutionRows, *, request: bool = True, run: bool = True) -> AuthzService:
    rights = [("can_view", f"room:{rows.room.id}")]
    if request:
        rights.append(("can_request", f"room:{rows.room.id}"))
    if run:
        rights.append(("can_run", f"agent:{rows.agent.id}"))
    return AuthzService(FakeAuthz(allow(*rights)), mode="enforce")


async def grant_agent_to_requester(db: AsyncSession, rows: ExecutionRows) -> ResourceGrant:
    grant = ResourceGrant(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        resource_type="agent",
        resource_id=rows.agent.id,
        relation="consumer",
        principal_type="user",
        principal_id=rows.actor.user_id,
    )
    db.add(grant)
    await db.flush()
    return grant


async def test_system_sources_pin_attempt_requester_binding_and_conversation(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    service = enforced(rows)
    assignment = await room_context_for_assignment(db, rows.assignment.id, authz=service)
    stored_input = await room_context_for_input(db, rows.input.id, authz=service)
    run = await room_context_for_run(db, rows.run.id, actor=rows.actor, authz=service)
    for scope in (assignment, stored_input, run):
        assert scope.user_id == rows.request.requester_user_id
        assert scope.room_id == rows.room.id
        assert scope.request_id == rows.request.id
        assert scope.task_id == rows.task.id
        assert scope.assignment_id == rows.assignment.id
        assert scope.member_period_id == rows.period.id
        assert scope.binding_id == rows.binding.id
        assert scope.conversation_id == rows.conversation.id
        assert scope.agent_id == rows.agent.id
    assert stored_input.input_id == rows.input.id
    assert run.run_id == rows.run.id
    assert (await recheck_room_execution(db, run, authz=service)) == run
    with pytest.raises(AppError) as private:
        await resolve_conversation_actor(db, rows.conversation.id, rows.actor.user_id)
    assert private.value.status == 404


async def test_system_entries_refuse_other_actor_organization_or_conversation(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    other = await seed_unit_room_execution(db)
    for resolve, key in (
        (room_context_for_assignment, rows.assignment.id),
        (room_context_for_input, rows.input.id),
        (room_context_for_run, rows.run.id),
    ):
        for wrong_actor in (unit_context(OTHER_USER_ID), replace(rows.actor, org_id=OTHER_ORG_ID)):
            with pytest.raises(AppError) as error:
                await resolve(db, key, authz=enforced(rows), actor=wrong_actor)
            assert error.value.status == 404
        with pytest.raises(AppError) as hidden:
            await resolve(db, key, authz=enforced(rows), conversation_id=other.conversation.id)
        assert hidden.value.status == 404


async def test_no_lineage_for_unbound_input_or_physical_run_of_same_owner(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    unrelated_run = ConversationRun(
        tenant_id=rows.actor.tenant_id,
        org_id=rows.actor.org_id,
        user_id=rows.actor.user_id,
        agent_id=rows.agent.id,
        conversation_id=rows.conversation.id,
        source="chat",
        run_source="CHAT",
        status="completed",
        is_active=False,
    )
    unrelated_input = ConversationRunInput(
        user_id=rows.actor.user_id,
        agent_id=rows.agent.id,
        conversation_id=rows.conversation.id,
        client_request_id=str(uuid4()),
        source="chat",
        position=2,
        input_payload={},
    )
    db.add_all([unrelated_run, unrelated_input])
    await db.flush()
    for resolve, key in (
        (room_context_for_input, unrelated_input.id),
        (room_context_for_run, unrelated_run.id),
    ):
        with pytest.raises(AppError) as error:
            await resolve(db, key, authz=enforced(rows))
        assert error.value.status == 404


async def test_same_thread_second_attempt_invalidates_old_run_input_and_approval(
    db: AsyncSession,
) -> None:
    first = await seed_unit_room_execution(db, waiting_approval=True)
    assert first.approval is not None
    service = enforced(first)
    original = await room_context_for_approval(
        db, first.approval.id, actor=first.actor, authz=service
    )
    assert original.run_id == first.run.id
    next_attempt = await next_room_attempt(db, first)
    assert first.conversation.id == next_attempt.conversation.id
    valid = await room_context_for_run(db, next_attempt.run.id, authz=service)
    assert valid.assignment_id != original.assignment_id
    for resolve, key in (
        (room_context_for_assignment, first.assignment.id),
        (room_context_for_run, first.run.id),
        (room_context_for_input, first.input.id),
        (room_context_for_approval, first.approval.id),
    ):
        with pytest.raises(AppError) as error:
            await resolve(db, key, authz=service)
        assert error.value.status == 404


async def test_confirmed_rejoin_does_not_reopen_previous_period(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    allowed = enforced(rows)
    scope = await room_context_for_run(db, rows.run.id, authz=allowed)
    rows.period.ended_at = datetime.now(UTC)
    await db.flush()
    [renewed] = await seed_confirmed_membership(db, rows.actor.user_id, rows.room)
    assert renewed.id != scope.member_period_id
    for entry in (
        recheck_room_execution(db, scope, authz=allowed),
        room_context_for_run(db, rows.run.id, authz=allowed),
    ):
        with pytest.raises(AppError) as error:
            await entry
        assert error.value.status == 404


@pytest.mark.parametrize("mode", ["fixed", "per_user"])
async def test_shared_agent_pins_requester_and_credential_subject(
    db: AsyncSession, mode: str
) -> None:
    rows = await seed_unit_room_execution(db, agent_owner_id=OTHER_USER_ID, identity_mode=mode)
    await grant_agent_to_requester(db, rows)
    for rollout in ("legacy", "shadow"):
        owner_only = AuthzService(FakeAuthz(), mode=rollout)
        with pytest.raises(AppError) as hidden:
            await room_context_for_run(db, rows.run.id, authz=owner_only)
        assert hidden.value.status == 404
    service = enforced(rows)
    proof = await room_context_for_run(db, rows.run.id, authz=service)
    assert proof.user_id == TEST_USER_ID
    assert proof.credential_subject_user_id == (OTHER_USER_ID if mode == "fixed" else TEST_USER_ID)
    rows.agent.identity_mode = "per_user" if mode == "fixed" else "fixed"
    await db.flush()
    with pytest.raises(AppError) as error:
        await recheck_room_execution(db, proof, authz=service)
    assert error.value.status == 404


@pytest.mark.parametrize("authorization", ["can_request", "can_run", "unavailable"])
async def test_each_recheck_takes_fresh_independent_room_and_agent_verdicts(
    db: AsyncSession, rows: ExecutionRows, authorization: str
) -> None:
    current = await room_context_for_run(db, rows.run.id, authz=enforced(rows))
    service = (
        AuthzService(Unavailable(), mode="enforce")
        if authorization == "unavailable"
        else enforced(
            rows,
            request=authorization != "can_request",
            run=authorization != "can_run",
        )
    )
    with pytest.raises(AppError) as error:
        await recheck_room_execution(db, current, authz=service)
    if authorization == "unavailable":
        assert error.value.status == 503
    else:
        assert error.value.status in (403, 404)


async def test_retired_admission_cannot_keep_running_on_retained_snapshot(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    service = enforced(rows)
    proof = await room_context_for_run(db, rows.run.id, authz=service)
    rows.roster.agent_id = None
    await db.flush()
    with pytest.raises(AppError) as error:
        await recheck_room_execution(db, proof, authz=service)
    assert error.value.status == 404


async def test_disabled_rollout_drains_running_work_and_operator_stop_denies(
    db: AsyncSession, rows: ExecutionRows, monkeypatch: pytest.MonkeyPatch
) -> None:
    service = enforced(rows)
    scope = await room_context_for_run(db, rows.run.id, authz=service)
    tenant = await db.get(Tenant, rows.actor.tenant_id)
    assert tenant is not None
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.flush()
    with pytest.raises(AppError) as blocked:
        await room_context_for_input(db, rows.input.id, authz=service)
    assert blocked.value.code == "ROOM_READ_ONLY"
    draining = await recheck_room_execution(db, scope, authz=service)
    assert draining.assignment_id == scope.assignment_id
    monkeypatch.setattr(settings, "projects_rooms_enabled", False)
    with pytest.raises(AppError) as error:
        await recheck_room_execution(db, draining, authz=service)
    assert error.value.status == 404


async def test_approval_cannot_delegate_requester_decision_to_another_member(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    assert rows.approval is not None
    service = enforced(rows)
    assert (
        await room_context_for_approval(db, rows.approval.id, actor=rows.actor, authz=service)
    ).run_id == rows.run.id
    with pytest.raises(AppError) as foreign:
        await room_context_for_approval(
            db, rows.approval.id, actor=unit_context(OTHER_USER_ID), authz=service
        )
    assert foreign.value.status == 404
    rows.approval.decider_user_id = OTHER_USER_ID
    await db.flush()
    with pytest.raises(AppError) as mismatch:
        await room_context_for_approval(db, rows.approval.id, actor=rows.actor, authz=service)
    assert mismatch.value.status == 404


@pytest.mark.parametrize("changed", ["sender", "source", "client_id", "run_identity"])
async def test_cached_run_revalidates_input_sender_and_run_identity(
    db: AsyncSession, rows: ExecutionRows, changed: str
) -> None:
    service = enforced(rows)
    scope = await room_context_for_run(db, rows.run.id, authz=service)
    if changed == "sender":
        rows.input.sender_task_id = uuid4()
    elif changed == "source":
        rows.input.source = "trigger"
    elif changed == "client_id":
        rows.input.client_request_id = f"room:{uuid4()}"
    else:
        rows.run.credential_subject_user_id = OTHER_USER_ID
    await db.flush()
    with pytest.raises(AppError) as error:
        await recheck_room_execution(db, scope, authz=service)
    assert error.value.status == 404


async def test_committed_local_revocation_vetoes_stale_remote_allow(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    from tests.authz.revocation_testkit import revoke

    service = enforced(rows)
    scope = await room_context_for_run(db, rows.run.id, authz=service)
    marker_id = await revoke(
        db,
        rows.actor.org_id,
        rows.actor.tenant_id,
        "grant",
        f"agent:{rows.agent.id}",
        f"user:{rows.actor.user_id}",
    )
    with pytest.raises(AppError) as error:
        await recheck_room_execution(db, scope, authz=service)
    assert error.value.status == 503
    marker = await db.get_one(AuthzRevocation, marker_id)
    marker.finalized_at = datetime.now(UTC)
    await db.commit()
    assert await recheck_room_execution(db, scope, authz=service) == scope


@pytest.mark.parametrize("mode", ["fixed", "per_user"])
async def test_approval_subject_is_requester_even_when_shared_agent_uses_owners_credentials(
    db: AsyncSession, mode: str
) -> None:
    rows = await seed_unit_room_execution(
        db, waiting_approval=True, agent_owner_id=OTHER_USER_ID, identity_mode=mode
    )
    await grant_agent_to_requester(db, rows)
    assert rows.approval is not None
    proof = await room_context_for_approval(
        db, rows.approval.id, actor=rows.actor, authz=enforced(rows)
    )
    assert proof.access == "decision"
    assert proof.user_id == rows.approval.subject_user_id == TEST_USER_ID
    assert proof.credential_subject_user_id == (OTHER_USER_ID if mode == "fixed" else TEST_USER_ID)


async def test_call_rechecks_current_budget_after_preflight(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    service = enforced(rows)
    scope = await room_context_for_run(db, rows.run.id, authz=service)
    rows.request.deadline_at = datetime.now(UTC) - timedelta(seconds=1)
    await db.flush()
    with pytest.raises(RoomBudgetExceeded) as exceeded:
        await recheck_room_execution(db, scope, before_tool=True, authz=service)
    assert exceeded.value.reason == "elapsed"


@pytest.mark.parametrize("changed", ["assignment", "conversation", "run"])
async def test_physical_run_keeps_matching_policy_through_its_binding(
    db: AsyncSession, rows: ExecutionRows, changed: str
) -> None:
    service = enforced(rows)
    original = await room_context_for_run(db, rows.run.id, authz=service)
    if changed == "assignment":
        rows.assignment.policy_hash = "c" * 64
    elif changed == "conversation":
        rows.conversation.runtime_policy_version = (original.policy_version or 0) + 1
    else:
        rows.run.runtime_policy_hash = "b" * 64
    await db.flush()
    with pytest.raises(AppError) as error:
        await room_context_for_run(db, rows.run.id, authz=service)
    assert error.value.status == 404


async def test_failed_input_cannot_authorize_its_still_active_physical_run(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    service = enforced(rows)
    assert (await room_context_for_input(db, rows.input.id, authz=service)).run_id == rows.run.id
    rows.input.status = "failed"
    await db.flush()
    for resolve, key in (
        (room_context_for_input, rows.input.id),
        (room_context_for_run, rows.run.id),
    ):
        with pytest.raises(AppError) as error:
            await resolve(db, key, authz=service)
        assert error.value.status == 404


async def test_history_cannot_make_a_stale_pending_approval_readable(
    db: AsyncSession,
) -> None:
    rows = await seed_unit_room_execution(db, waiting_approval=True)
    approval = rows.approval
    assert approval is not None
    await next_room_attempt(db, rows)
    with pytest.raises(AppError) as error:
        await room_context_for_approval(
            db, approval.id, actor=rows.actor, stage="history", authz=enforced(rows)
        )
    assert error.value.status == 404


async def test_room_lock_rejects_preflight_after_org_authz_epoch_changes(
    db: AsyncSession,
    rows: ExecutionRows,
) -> None:
    await db.commit()
    proof = await room_context_for_run(db, rows.run.id, authz=enforced(rows))
    org = await db.get_one(Organization, rows.actor.org_id)
    org.authz_epoch += 1
    await db.flush()
    await lock_room_command(db, rows.actor, rows.room.id)
    with pytest.raises(AppError) as error:
        await recheck_room_execution_locked(db, proof)
    assert error.value.status == 404


async def test_stale_remote_allow_cannot_replace_removed_agent_share(db: AsyncSession) -> None:
    rows = await seed_unit_room_execution(db, agent_owner_id=OTHER_USER_ID)
    grant = await grant_agent_to_requester(db, rows)
    service = enforced(rows)
    original = await room_context_for_run(db, rows.run.id, authz=service)
    assert original.credential_subject_user_id == OTHER_USER_ID
    # The SQL grant is already retired; this replica still receives the old FGA answer.
    grant.state = "revoked"
    await db.flush()
    with pytest.raises(AppError) as error:
        await recheck_room_execution(db, original, authz=service)
    assert error.value.status == 404


async def test_room_preflight_cannot_cross_savepoints(
    db: AsyncSession, rows: ExecutionRows
) -> None:
    service = enforced(rows)
    scope = await room_context_for_run(db, rows.run.id, authz=service)
    assert room_execution_preflight_current(db, scope)
    async with db.begin_nested():
        assert not room_execution_preflight_current(db, scope)
        assert await recheck_room_execution(db, scope, authz=service) == scope
        assert room_execution_preflight_current(db, scope)
    assert not room_execution_preflight_current(db, scope)
