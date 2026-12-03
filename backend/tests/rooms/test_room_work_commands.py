"""Room commands pin consent, billing identity and retries to one assignment attempt."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Literal
from uuid import uuid4

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.exceptions import AppError
from app.feature_settings import PROJECTS_ROOMS, with_feature
from app.models.agent import Agent
from app.models.authz import ResourceGrant
from app.models.organization import Tenant
from app.models.room_work import RoomAssignment, RoomTask
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomExecutionBinding
from app.schemas.conversation_gate import SETTINGS_KEY, WEB_PUBLISHED_KEY, ConversationGateConfig
from app.services.room_work_commands import advance_room_work_command
from app.services.rooms import set_archived
from tests.conftest import TestSession
from tests.rooms.member_period_fixture import seed_confirmed_membership
from tests.rooms.room_work_command_fixture import CommandWork, make_command_work


@pytest.fixture
async def work(db: AsyncSession) -> CommandWork:
    return await make_command_work(db)


@pytest.mark.parametrize("operation", ["reassign", "retry"])
async def test_manager_proposal_does_not_start_or_stop_work(
    work: CommandWork, operation: Literal["reassign", "retry"]
) -> None:
    manager_key = uuid4()
    target = work.new_agent_id if operation == "reassign" else None
    if operation == "retry":
        await work.send(work.manager, "cancel", expected=work.original)
    [before] = await work.attempts()
    prior_deliveries = await work.deliveries()
    proposal = await work.send(
        work.manager, operation, expected=before.id, target=target, key=manager_key
    )
    assert proposal.proposal_id == proposal.id
    [after] = await work.attempts()
    assert (after.id, after.status, after.binding_id) == (
        before.id,
        before.status,
        before.binding_id,
    )
    assert await work.deliveries() == prior_deliveries
    assert (
        await work.send(work.manager, operation, expected=before.id, target=target, key=manager_key)
        == proposal
    )

    with pytest.raises(AppError) as self_confirmed:
        await work.send(work.manager, "confirm_proposal", expected=before.id, proposal=proposal.id)
    assert self_confirmed.value.status == 404
    with pytest.raises(AppError) as collision:
        await work.send(work.manager, "cancel", expected=before.id, key=manager_key)
    assert collision.value.status == 409
    assert [attempt.id for attempt in await work.attempts()] == [before.id]


async def test_confirmation_starts_one_attempt_and_replays_each_original_receipt(
    work: CommandWork,
    db: AsyncSession,
) -> None:
    proposal_key, confirm_key = uuid4(), uuid4()
    proposal = await work.send(
        work.manager, "reassign", expected=work.original, target=work.new_agent_id, key=proposal_key
    )
    confirmed = await work.send(
        work.scene.actor,
        "confirm_proposal",
        expected=work.original,
        proposal=proposal.id,
        key=confirm_key,
    )
    assert (confirmed.status, confirmed.assignment_id) == ("stopping", work.original)
    assert [row.id for row in await work.attempts()] == [work.original]
    await work.advance(confirmed)
    old, new = await work.attempts()
    assert new.id != old.id and (new.agent_id, new.attempt_no) == (work.new_agent_id, 2)
    assert not old.is_current and new.is_current
    binding = await db.get(RoomExecutionBinding, new.binding_id)
    assert binding is not None and binding.requester_user_id == work.scene.actor.user_id
    assert (
        binding.conversation_id
        != (
            await db.scalars(
                select(RoomExecutionBinding.conversation_id).where(
                    RoomExecutionBinding.id == old.binding_id
                )
            )
        ).one()
    )

    assert (
        await work.send(
            work.scene.actor,
            "confirm_proposal",
            expected=old.id,
            proposal=proposal.id,
            key=confirm_key,
        )
        == confirmed
    )
    assert (
        await work.send(
            work.manager, "reassign", expected=old.id, target=work.new_agent_id, key=proposal_key
        )
        == proposal
    )
    with pytest.raises(AppError) as stale:
        await work.send(work.manager, "cancel", expected=old.id)
    assert (stale.value.status, stale.value.code) == (409, "ROOM_WORK_STALE")
    assert [row.id for row in await work.attempts()] == [old.id, new.id]


async def test_manager_cancel_and_requester_retry_preserve_attempt_history(
    work: CommandWork,
) -> None:
    key = uuid4()
    receipt = await work.send(work.manager, "cancel", expected=work.original, key=key)
    [stopped] = await work.attempts()
    assert stopped.status == "canceled"
    retried = await work.send(work.scene.actor, "retry", expected=stopped.id)
    assert (retried.status, retried.assignment_id) == ("stopping", stopped.id)
    await work.advance(retried)
    old, new = await work.attempts()
    assert (new.agent_id, new.attempt_no) == (old.agent_id, 2)
    assert old.status == "canceled" and not old.is_current and new.is_current
    assert await work.send(work.manager, "cancel", expected=old.id, key=key) == receipt


async def test_rejoining_room_does_not_restore_consent_for_existing_request(
    work: CommandWork, db: AsyncSession
) -> None:
    proposal = await work.send(
        work.manager, "reassign", expected=work.original, target=work.new_agent_id
    )
    period = work.scene.period
    period.ended_at = datetime.now(UTC)
    await db.flush()
    [rejoined] = await seed_confirmed_membership(db, work.scene.actor.user_id, work.scene.room)
    assert rejoined.id != period.id
    await db.commit()

    with pytest.raises(AppError) as revoked:
        await work.send(
            work.scene.actor, "confirm_proposal", expected=work.original, proposal=proposal.id
        )
    assert (revoked.value.status, revoked.value.code) == (404, "ROOM_NOT_FOUND")
    assert [row.id for row in await work.attempts()] == [work.original]
    assert list(await db.scalars(select(RoomWorkCommand.id))) == [proposal.id]


async def test_proposal_cannot_be_confirmed_after_same_task_changed_attempt(
    work: CommandWork,
) -> None:
    proposal = await work.send(
        work.manager, "reassign", expected=work.original, target=work.new_agent_id
    )
    await work.send(work.manager, "cancel", expected=work.original)
    retry = await work.send(work.scene.actor, "retry", expected=work.original)
    await work.advance(retry)
    _, new = await work.attempts()
    with pytest.raises(AppError) as stale:
        await work.send(
            work.scene.actor, "confirm_proposal", expected=work.original, proposal=proposal.id
        )
    assert stale.value.status == 409
    with pytest.raises(AppError) as rebound:
        await work.send(work.scene.actor, "confirm_proposal", expected=new.id, proposal=proposal.id)
    assert rebound.value.status == 409
    assert [row.id for row in await work.attempts()] == [work.original, new.id]


async def test_former_manager_with_only_member_rights_cannot_stop_work(
    work: CommandWork, db: AsyncSession
) -> None:
    grant = (
        await db.scalars(
            select(ResourceGrant).where(
                ResourceGrant.resource_type == "room",
                ResourceGrant.resource_id == work.scene.room.id,
                ResourceGrant.principal_id == work.manager.user_id,
            )
        )
    ).one()
    grant.relation = "member"
    await db.commit()
    with pytest.raises(AppError) as denied:
        await work.send(work.manager, "cancel", expected=work.original)
    assert denied.value.status == 403
    [current] = await work.attempts()
    assert current.status != "canceled"
    assert list(await db.scalars(select(RoomWorkCommand.id))) == []


async def test_rejected_proposal_cannot_start_a_new_attempt(work: CommandWork) -> None:
    key = uuid4()
    proposal = await work.send(
        work.manager, "reassign", expected=work.original, target=work.new_agent_id
    )
    rejection = await work.send(
        work.scene.actor, "reject_proposal", expected=work.original, proposal=proposal.id, key=key
    )
    assert (
        await work.send(
            work.scene.actor,
            "reject_proposal",
            expected=work.original,
            proposal=proposal.id,
            key=key,
        )
        == rejection
    )
    with pytest.raises(AppError) as closed:
        await work.send(
            work.scene.actor, "confirm_proposal", expected=work.original, proposal=proposal.id
        )
    assert closed.value.status == 409
    [original] = await work.attempts()
    assert original.is_current and original.status != "canceled"


async def test_requester_confirms_first_assignment_for_unassigned_task(
    work: CommandWork, db: AsyncSession
) -> None:
    original = await db.get_one(RoomTask, work.task_id)
    unassigned = RoomTask(
        tenant_id=original.tenant_id,
        org_id=original.org_id,
        room_id=original.room_id,
        request_id=original.request_id,
        initial_room_agent_id=None,
    )
    db.add(unassigned)
    await db.commit()
    work = replace(work, task_id=unassigned.id)
    proposal = await work.send(work.manager, "reassign", expected=None, target=work.new_agent_id)
    assert await work.attempts() == []
    accepted = await work.send(
        work.scene.actor, "confirm_proposal", expected=None, proposal=proposal.id
    )
    [first] = await work.attempts()
    assert (accepted.assignment_id, first.attempt_no, first.agent_id) == (
        first.id,
        1,
        work.new_agent_id,
    )


@pytest.mark.parametrize("decision", ["confirm_failure", "confirm_retry"])
@pytest.mark.parametrize("enabled", [True, False])
async def test_unknown_effect_needs_explicit_requester_decision(
    work: CommandWork,
    db: AsyncSession,
    decision: Literal["confirm_failure", "confirm_retry"],
    *,
    enabled: bool,
) -> None:
    current = await db.get_one(RoomAssignment, work.original)
    # The physical observer has finished the run and left an external write for human review.
    current.status = "waiting"
    current.wait_reason = "result_unknown"
    current.outcome = "stop_unconfirmed"
    await db.commit()
    with pytest.raises(AppError) as implicit_retry:
        await work.send(work.scene.actor, "retry", expected=work.original)
    assert implicit_retry.value.status == 409
    with pytest.raises(AppError) as manager_decision:
        await work.send(work.manager, decision, expected=work.original)
    assert manager_decision.value.status == 404
    if not enabled:
        tenant = await db.get_one(Tenant, work.scene.actor.tenant_id)
        tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
        # SQLite stores server timestamps to the second. Give each settings edit its own ETag.
        tenant.updated_at += timedelta(seconds=1)
        await db.commit()
    choice = await work.send(work.scene.actor, decision, expected=work.original)
    history = await work.attempts()
    if decision == "confirm_failure":
        [failed] = history
        assert (failed.status, failed.outcome) == ("failed", "confirmed_failure")
    elif not enabled:
        [held] = history
        assert (choice.status, held.wait_reason, held.hold_reason) == (
            "held",
            "held",
            "confirmed_retry",
        )
        tenant = await db.get_one(Tenant, work.scene.actor.tenant_id)
        tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, True)
        tenant.updated_at += timedelta(seconds=1)
        await db.commit()
        await work.advance(choice)
        previous, resumed = await work.attempts()
        assert not previous.is_current and resumed.force_new_conversation
    else:
        old, fresh = history
        assert fresh.id == choice.assignment_id and fresh.force_new_conversation
        assert (old.is_current, old.outcome, fresh.is_current) == (False, "confirmed_retry", True)
        assert fresh.binding_id is not None and fresh.binding_id != old.binding_id


async def test_deferred_retry_keeps_unknown_result_if_protection_changes(
    work: CommandWork, db: AsyncSession
) -> None:
    previous = await db.get_one(RoomAssignment, work.original)
    previous.status, previous.wait_reason, previous.outcome = (
        "waiting",
        "result_unknown",
        "stop_unconfirmed",
    )
    tenant = await db.get_one(Tenant, work.scene.actor.tenant_id)
    tenant.settings = with_feature(tenant.settings, PROJECTS_ROOMS, False)
    await db.commit()
    receipt = await work.send(work.scene.actor, "confirm_retry", expected=work.original)
    assert receipt.status == "held"

    # The requester's confirmation reached the server while dispatch was paused.
    # Enabling Rooms under changed protection cannot reuse the earlier inspection.
    tenant.settings = {
        **with_feature(tenant.settings, PROJECTS_ROOMS, True),
        SETTINGS_KEY: ConversationGateConfig(web_mode="enforce").model_dump(mode="json"),
        WEB_PUBLISHED_KEY: True,
    }
    await db.commit()
    for _ in range(2):
        async with TestSession() as recovery:
            await advance_room_work_command(recovery, receipt.id, authz=work.authz)
            await recovery.commit()
    [retained] = await work.attempts()
    command = await db.get_one(RoomWorkCommand, receipt.id, populate_existing=True)
    assert (command.status, command.result_assignment_id) == ("rejected", None)
    assert (retained.id, retained.status, retained.wait_reason, retained.hold_reason) == (
        work.original,
        "waiting",
        "result_unknown",
        None,
    )
    assert len(await work.deliveries()) == 1


async def test_changed_connection_identity_requires_new_proposal(
    work: CommandWork, db: AsyncSession
) -> None:
    proposal = await work.send(
        work.manager, "reassign", expected=work.original, target=work.new_agent_id
    )
    stored = await db.get_one(RoomWorkCommand, proposal.id)
    terms = stored.snapshot["terms"]
    assert isinstance(terms, dict)
    assert terms["billed_user_id"] == str(work.scene.actor.user_id)
    assert terms["target_agent_id"] == str(work.new_agent_id)
    target = await db.get_one(Agent, work.new_agent_id)
    target.identity_mode = "per_user" if target.identity_mode == "fixed" else "fixed"
    await db.commit()
    with pytest.raises(AppError) as changed:
        await work.send(
            work.scene.actor, "confirm_proposal", expected=work.original, proposal=proposal.id
        )
    assert (changed.value.status, changed.value.code) == (409, "ROOM_WORK_STALE")
    assert [row.id for row in await work.attempts()] == [work.original]


@pytest.mark.parametrize("when", ["proposed", "ready"])
async def test_archive_restore_invalidates_old_proposal_and_deferred_rotation(
    work: CommandWork, when: Literal["proposed", "ready"], db: AsyncSession
) -> None:
    proposal = await work.send(
        work.manager, "reassign", expected=work.original, target=work.new_agent_id
    )
    decision = None
    if when == "ready":
        decision = await work.send(
            work.scene.actor, "confirm_proposal", expected=work.original, proposal=proposal.id
        )
        assert decision.status == "stopping"
    for archive in (True, False):
        async with TestSession() as lifecycle:
            await set_archived(
                lifecycle, work.scene.actor, work.authz, work.scene.room.id, archive=archive
            )

    if decision is None:
        with pytest.raises(AppError) as outdated:
            await work.send(
                work.scene.actor, "confirm_proposal", expected=work.original, proposal=proposal.id
            )
        assert outdated.value.status == 409
    else:
        await advance_room_work_command(db, decision.id, authz=work.authz)
        await db.commit()
        command = await db.get_one(RoomWorkCommand, decision.id)
        assert command.status == "superseded"
    assert [row.id for row in await work.attempts()] == [work.original]
    fresh = await work.send(
        work.manager, "reassign", expected=work.original, target=work.new_agent_id
    )
    assert fresh.proposal_id == fresh.id and fresh.id != proposal.id
