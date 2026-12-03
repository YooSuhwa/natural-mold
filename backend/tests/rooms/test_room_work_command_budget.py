"""A replacement stays authorized while another physical run awaits its usage posting."""

from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import bind_request_authz
from app.authz.room_execution_scope import room_context_for_input
from app.models.conversation_run import ConversationRun
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomDelivery
from app.services.chat.usage import save_token_usage
from app.services.conversation_run_queue_claim import claim_next_input
from app.services.conversation_run_state import transition_run
from app.services.room_usage import room_spend
from app.services.room_work import admit_room_request
from app.services.room_work_commands import advance_room_work_command
from app.tenancy.attribution import run_usage_columns
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import make_direct_message
from tests.rooms.room_work_command_fixture import CommandWork, make_command_work


async def _start_other_run(db: AsyncSession, work: CommandWork) -> ConversationRun:
    scene = work.scene
    agent = scene.agents[0]
    message = await make_direct_message(db, scene.room, scene.period, [agent.id])
    await db.commit()
    request = await admit_room_request(
        db, scene.actor, message_id=message.id, agent_ids=[agent.id], authz=work.authz
    )
    delivery = (
        await db.scalars(select(RoomDelivery).where(RoomDelivery.request_id == request.id))
    ).one()
    assert delivery.input_id is not None and delivery.assignment_id != work.original
    await db.commit()

    await bind_request_authz(work.authz)
    context = await room_context_for_input(
        db, delivery.input_id, actor=scene.actor, authz=work.authz
    )
    claim = await claim_next_input(db, conversation_id=context.conversation_id, context=context)
    assert claim is not None
    await transition_run(db, claim.run, "running")
    await db.commit()
    return claim.run


async def test_approved_reassignment_waits_for_measured_usage_then_rotates_once(
    db: AsyncSession,
) -> None:
    work = await make_command_work(db, strict_cost=True)
    scene = work.scene
    proposed = await work.send(
        work.manager, "reassign", expected=work.original, target=work.new_agent_id
    )
    key = uuid4()
    accepted = await work.send(
        scene.actor, "confirm_proposal", expected=work.original, proposal=proposed.id, key=key
    )
    assert (accepted.status, accepted.assignment_id) == ("stopping", work.original)
    [old] = await work.attempts()
    assert old.status == "canceled" and old.binding_id is not None
    run = await _start_other_run(db, work)
    assert (await room_spend(db, room_id=scene.room.id)).pending_count == 1

    async with TestSession() as worker:
        await advance_room_work_command(worker, accepted.id, authz=work.authz)
        await worker.commit()
        command = await worker.get_one(RoomWorkCommand, accepted.id)
        assert command.status == "ready" and command.result_assignment_id is None
    assert [row.id for row in await work.attempts()] == [old.id]

    await transition_run(db, run, "completed")
    posting = await save_token_usage(
        db,
        conversation_id=run.conversation_id,
        agent_id=run.agent_id,
        model_name="scripted",
        prompt_tokens=2,
        completion_tokens=1,
        total_tokens=3,
        estimated_cost=0,
        run_id=run.id,
        attribution=await run_usage_columns(db, run),
    )
    spend = await room_spend(db, room_id=scene.room.id)
    assert posting.room_id == scene.room.id
    assert (spend.total_tokens, spend.unpriced_count, spend.pending_count) == (3, 0, 0)

    await work.advance(accepted)
    await work.advance(accepted)
    assert accepted == await work.send(
        scene.actor, "confirm_proposal", expected=work.original, proposal=proposed.id, key=key
    )
    previous, replacement = await work.attempts()
    assert previous.id == old.id and not previous.is_current
    assert replacement.is_current and replacement.attempt_no == 2
    assert replacement.agent_id == work.new_agent_id
    assert len(await work.deliveries()) == 2
