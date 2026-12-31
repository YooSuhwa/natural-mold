"""Prove the transitive input history using immutable sequence and consumption records."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import same_private_scope
from app.chat_recovery.fence import ExecutionPermissionChanged, RunFence
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import current_web_ingress_policy
from app.models.conversation import Conversation
from app.models.team import Message, Split, Task, Team
from app.services.execution_contract.identity import ContractError, digest
from app.team.access import Bound, deny, owner, pair, resolve, screen, stored_pins


def dependencies(
    rows: list[Message],
    sender: UUID,
    before: Message | None = None,
    *,
    batch: frozenset[UUID] = frozenset(),
) -> set[UUID]:
    wanted = set()
    for row in rows:
        if before and row.sequence >= before.sequence:
            break
        if before and row.id == before.question_id:
            wanted.add(row.id)
        if row.recipient_id != sender or not row.consuming_run_id:
            continue
        if (row.read_at is None or not row.consuming_checkpoint) and row.id not in batch:
            raise deny()
        wanted.add(row.id)
    return wanted


async def pending_inputs(
    db: AsyncSession, team: Team, rows: list[Message], fence: RunFence
) -> frozenset[UUID]:
    """Keep concurrent inputs in the proof graph without counting them as consumed."""
    from app.models.execution_contract import Reservation
    from app.models.team import Delivery

    inputs = [
        row
        for row in rows
        if row.state == "inflight" and not row.read_at and not row.consuming_checkpoint
    ]
    if not inputs:
        return frozenset()
    active = set(
        await db.execute(
            select(Delivery.task_id, Delivery.run_id, Delivery.generation)
            .join(Reservation, Reservation.reservation_id == Delivery.reservation_id)
            .where(
                Delivery.team_id == team.id,
                Delivery.run_id == fence.run_id,
                Delivery.generation == fence.generation,
                Delivery.active.is_(True),
                Delivery.state == "dispatched",
                Delivery.message_id.in_([row.id for row in inputs]),
                Reservation.tenant_id == team.tenant_id,
                Reservation.org_id == team.org_id,
                Reservation.effect_id == Delivery.effect_id,
                Reservation.state == "dispatching",
            )
        )
    )
    return frozenset(
        row.id
        for row in inputs
        if (row.recipient_id, row.consuming_run_id, row.consuming_generation) in active
    )


async def check_context(
    db: AsyncSession,
    ctx: OrgContext,
    team: Team,
    *,
    sender: UUID | None = None,
    before: Message | None = None,
    consumer: UUID | None = None,
    active: RunFence | None = None,
) -> dict[UUID, Bound]:
    """The members behind the messages that were proved, by task."""
    if not consumer:
        await returned_outputs(db, ctx, team)
    snapshot = (
        await db.execute(
            select(Team.sequence, Message)
            .select_from(Team)
            .filter_by(**owner(ctx), id=team.id)
            .outerjoin(
                Message,
                (Message.team_id == Team.id) & same_private_scope(Message, Team),
            )
            .order_by(Message.sequence)
            .execution_options(populate_existing=True)
        )
    ).all()
    rows = [row for _, row in snapshot if row is not None]
    if (
        not snapshot
        or len(rows) != snapshot[0][0]
        or any(row.sequence != n for n, row in enumerate(rows, start=1))
    ):
        raise deny()
    wanted = (
        dependencies(rows, sender, before)
        if sender
        else {
            m.id
            for m in rows
            if m.consuming_run_id and (not consumer or m.recipient_id == consumer)
        }
    )
    batch = (
        await pending_inputs(db, team, rows, active)
        if active and sender is None and consumer is None
        else frozenset()
    )
    actors: dict[UUID, Bound] = {}
    ran: set[tuple[UUID, UUID]] = set()
    rules = await current_web_ingress_policy(db, team.tenant_id) if wanted else None
    for row in reversed(rows):
        if row.id not in wanted:
            continue
        wanted.remove(row.id)
        if row.consuming_run_id and row.state in ("review", "canceled", "expired"):
            raise deny()
        for tid in (row.sender_id, row.recipient_id):
            if tid not in actors:
                pins = await stored_pins(db, ctx, team, tid)
                actors[tid] = await resolve(db, team, tid, pins, "publish")
        a, b = actors[row.sender_id], actors[row.recipient_id]
        from app.team.independent import same_member

        for member, run in ((a, row.source_run_id), (b, row.consuming_run_id)):
            if run and (member.task.id, run) not in ran:
                if not await same_member(db, member, run):
                    raise deny()
                ran.add((member.task.id, run))
        pair(a, b, answer=bool(row.question_id))
        safe, egress, ingress = await screen(db, a, b, row.body, rules)
        if (
            safe != row.body
            or digest(safe) != row.body_digest
            or (egress, ingress) != (row.outgoing_policy, row.incoming_policy)
        ):
            raise deny()
        if row.question_id:
            wanted.add(row.question_id)
        wanted.update(dependencies(rows, row.sender_id, row, batch=batch))
    if wanted:
        raise deny()
    return actors


async def authorize_conversations(db: AsyncSession, ctx: OrgContext, teams: list[Team]) -> None:
    if not teams:
        return
    from app.authz.organization_execution_gateway import acquire_execution_proof

    children = set(
        await db.scalars(
            select(Task.conversation_id)
            .filter_by(**owner(ctx), mode="independent")
            .where(Task.team_id.in_([team.id for team in teams]))
        )
    )
    if not children:
        return
    parents = {team.conversation_id for team in teams}
    if len(parents) != 1:
        raise deny()
    parent = await db.get_one(Conversation, teams[0].conversation_id)
    await acquire_execution_proof(
        db, ctx, root_agent_id=parent.agent_id, conversation_ids=tuple(sorted(parents | children))
    )


async def context_teams(db: AsyncSession, ctx: OrgContext, conversation_id: UUID) -> list[Team]:
    return list(
        await db.scalars(
            select(Team)
            .filter_by(**owner(ctx))
            .where(
                or_(
                    Team.sequence > 0,
                    Team.id.in_(select(Split.team_id).filter_by(**owner(ctx), state="returned")),
                ),
                or_(
                    Team.conversation_id == conversation_id,
                    Team.id.in_(
                        select(Task.team_id).filter_by(
                            **owner(ctx), mode="independent", conversation_id=conversation_id
                        )
                    ),
                ),
            )
            .order_by(Team.id)
        )
    )


async def require_current_context(
    db: AsyncSession, fence: RunFence, *, child: bool = False
) -> None:
    if not await can_read_thread(
        db, fence.tenant, fence.conversation_id, child=child, active=fence
    ):
        raise ExecutionPermissionChanged("Team input permission changed")


async def returned_outputs(db: AsyncSession, ctx: OrgContext, team: Team) -> None:
    from app.models.team import SplitAttempt
    from app.team.split_proof import seal

    entries = (
        await db.scalars(
            select(Split)
            .filter_by(**owner(ctx), team_id=team.id, state="returned")
            .execution_options(populate_existing=True)
        )
    ).all()
    if not entries:
        return
    root_id = await db.scalar(select(Task.id).filter_by(**owner(ctx), team_id=team.id, mode="root"))
    if not root_id:
        raise deny()
    root = await resolve(db, team, root_id, await stored_pins(db, ctx, team, root_id), "publish")
    marker = root.run.runtime_materialization_sha256
    for row in entries:
        attempt = await db.scalar(
            select(SplitAttempt)
            .filter_by(**owner(ctx), invocation_id=row.id)
            .order_by(SplitAttempt.generation.desc())
            .limit(1)
            .execution_options(populate_existing=True)
        )
        tid = await db.scalar(
            select(Task.id).filter_by(
                **owner(ctx), team_id=team.id, delegation_id=row.delegation_id
            )
        )
        if (
            not marker
            or not tid
            or root.run.id != row.run_id
            or not attempt
            or not row.result
            or attempt.state != "finished"
            or not attempt.checkpoint
            or not row.collected_by
            or attempt.authority_digest != seal(row, attempt, marker)
            or row.result_digest != digest([str(row.id), attempt.checkpoint, row.result])
        ):
            raise deny()
        source = await resolve(db, team, tid, await stored_pins(db, ctx, team, tid), "publish")
        pair(source, root)
        if (
            source.run.id != row.run_id
            or (source.task.mode == "dynamic") != (row.child_agent_id is None)
            or (row.child_agent_id and row.child_agent_id != source.participant.actor_agent_id)
            or (await screen(db, source, root, row.result))[0] != row.result
        ):
            raise deny()


async def can_read_thread(
    db: AsyncSession,
    ctx: OrgContext,
    conversation_id: UUID,
    *,
    public: bool = False,
    child: bool = False,
    active: RunFence | None = None,
) -> bool:
    """A public reader cannot establish a private participant's grants."""
    teams = await context_teams(db, ctx, conversation_id)
    from app.team.sources import authorized

    if (public and teams) or not await authorized(
        db, ctx, conversation_id, private=not (public or child), inputs=bool(teams) or child
    ):
        return False
    from app.authz.execution_lock_cursor import ExecutionProofError

    try:
        await authorize_conversations(db, ctx, teams)
        for team in teams:
            member = None
            if team.conversation_id != conversation_id:
                member = await db.scalar(
                    select(Task.id).filter_by(
                        **owner(ctx),
                        team_id=team.id,
                        conversation_id=conversation_id,
                        mode="independent",
                    )
                )
                if not member:
                    return False
            await check_context(db, ctx, team, consumer=member, active=active)
        return True
    except (ContractError, GateRejected, ExecutionProofError):
        return False


async def require_derived_read(db: AsyncSession, row: Conversation) -> None:
    if row.memory_external_content_at is None:
        return
    from app.error_codes import conversation_not_found

    if not row.org_id or not await can_read_thread(
        db, OrgContext(org_id=row.org_id, tenant_id=row.tenant_id, user_id=row.user_id), row.id
    ):
        raise conversation_not_found()
