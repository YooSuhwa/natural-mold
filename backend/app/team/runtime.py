from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.delegated_child_control import active_child, current_delegation_id
from app.authz.execution_access import Pins
from app.chat_recovery.fence import RunFence
from app.config import settings
from app.models.execution_contract import Participant
from app.models.team import Task, Team
from app.team.access import deny, join, owner, stored_pins
from app.team.messages import TeamSession


async def runtime_session(
    db: AsyncSession, fence: RunFence, *, create: bool = False
) -> TeamSession | None:
    from app.models.conversation_run import ConversationRun
    from app.team.lease import current_lease

    lease = current_lease.get()
    run = await db.get_one(ConversationRun, fence.run_id)
    if lease and (
        not run.runtime_materialized_at or run.runtime_materialization_sha256 != lease.digest
    ):
        raise deny()
    from app.team.split import child_scope

    split = child_scope.get()
    if split and split.dynamic:
        from app.team.split import dynamic_session

        return await dynamic_session(db, fence, split)
    if split:
        from app.team.split import locked

        _, _, entry, attempt = await locked(db, fence, split.team_id, split.key, split.lease)
        actor_child = active_child()
        if (
            not actor_child
            or entry.child_agent_id != actor_child.lifecycle.child_agent_id
            or entry.delegation_id != current_delegation_id()
            or split.fence != fence
            or entry.state != "running"
            or attempt.state != "executing"
        ):
            raise deny()
    ctx = fence.tenant
    child = active_child()
    delegation = current_delegation_id()
    if (
        fence.contract_version != 1
        or bool(child) != bool(delegation)
        or (
            child
            and (
                child.run_id != fence.run_id
                or (
                    not lease
                    and (
                        not child.lifecycle.recovery_pin
                        or child.lifecycle.session_scope is not None
                    )
                )
            )
        )
    ):
        raise deny()
    participants = select(Participant).filter_by(
        run_id=fence.run_id, tenant_id=ctx.tenant_id, org_id=ctx.org_id, caller_user_id=ctx.user_id
    )
    root = await db.scalar(participants.where(Participant.parent_path_id.is_(None)))
    if not root:
        raise deny()
    actor = root
    if child:
        actor = await db.scalar(
            participants.filter_by(
                parent_path_id=root.path_id, actor_agent_id=child.lifecycle.child_agent_id
            )
        )
        if not actor:
            raise deny()
    if (run.metadata_json or {}).get("team_question_start"):
        from app.team.activation import open_session

        if child:
            raise deny()
        return await open_session(db, fence, run)
    if lease and lease.binding.independent_job:
        from app.team.independent import join_job

        if (
            child
            or lease.binding.run_id != fence.run_id
            or lease.binding.conversation_id != fence.conversation_id
        ):
            raise deny()
        team, member = await join_job(db, fence, create=create)
        proofs = {member: Pins(ctx, fence.pins_for(None))}
        for tid in await db.scalars(select(Task.id).filter_by(team_id=team.id)):
            if tid != member:
                proofs[tid] = await stored_pins(db, ctx, team, tid)
        return TeamSession(team.id, member, fence, proofs)
    if create:
        await join(
            db,
            fence,
            root.participant_id,
            delegation=None,
            pins=Pins(ctx, fence.pins_for(None)),
            budget=settings.team_messaging_budget,
        )
        if child:
            await join(
                db,
                fence,
                actor.participant_id,
                delegation=delegation,
                pins=Pins(ctx, fence.pins_for(actor.actor_agent_id)),
            )
    team = await db.scalar(
        select(Team).filter_by(
            **owner(ctx), request_id=root.request_id, conversation_id=fence.conversation_id
        )
    )
    if not team:
        return None
    if not create and not child and not team.closed and run.source == "resume":
        pending = await db.scalar(
            select(Task.id)
            .filter_by(team_id=team.id, mode="root", state="running")
            .where(Task.participant_id != root.participant_id)
        )
        if pending:
            await join(
                db,
                fence,
                root.participant_id,
                delegation=None,
                pins=Pins(ctx, fence.pins_for(None)),
            )
    pins = {}
    current: UUID | None = None
    for task, person in await db.execute(
        select(Task, Participant)
        .join(Participant, Participant.participant_id == Task.participant_id)
        .where(Task.team_id == team.id, Participant.run_id == fence.run_id)
    ):
        pins[task.id] = Pins(
            ctx, fence.pins_for(person.actor_agent_id if task.mode == "delegated" else None)
        )
        if (
            task.delegation_id == (delegation or root.request_id)
            and task.participant_id == actor.participant_id
        ):
            current = task.id
    for tid in await db.scalars(select(Task.id).filter_by(team_id=team.id, mode="independent")):
        pins[tid] = await stored_pins(db, ctx, team, tid)
    return TeamSession(team.id, current, fence, pins) if current else None
