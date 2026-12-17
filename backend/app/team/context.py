"""Prove the transitive input history using immutable sequence and consumption records."""

from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.chat_recovery.fence import ExecutionPermissionChanged, RunFence
from app.conversation_gate.decisions import GateRejected
from app.models.team import Message, Task, Team
from app.services.execution_contract.identity import ContractError, digest
from app.team.access import Bound, deny, owner, pair, resolve, screen, stored_pins


def dependencies(rows: list[Message], sender: UUID, before: Message | None = None) -> set[UUID]:
    wanted = set()
    for row in rows:
        if before and row.sequence >= before.sequence:
            break
        if before and row.id == before.question_id:
            wanted.add(row.id)
        if row.recipient_id != sender or not row.consuming_run_id:
            continue
        if row.read_at is None or not row.consuming_checkpoint:
            raise deny()
        # A wall-clock comparison cannot exclude a source after skew or delayed commit.
        wanted.add(row.id)
    return wanted


async def check_context(
    db: AsyncSession,
    ctx: OrgContext,
    team: Team,
    *,
    sender: UUID | None = None,
    before: Message | None = None,
    consumer: UUID | None = None,
) -> None:
    rows = list(
        await db.scalars(
            select(Message).filter_by(**owner(ctx), team_id=team.id).order_by(Message.sequence)
        )
    )
    if len(rows) != team.sequence or any(row.sequence != n for n, row in enumerate(rows, start=1)):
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
    actors: dict[UUID, Bound] = {}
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

        if not await same_member(db, a, row.source_run_id) or (
            row.consuming_run_id and not await same_member(db, b, row.consuming_run_id)
        ):
            raise deny()
        pair(a, b, answer=bool(row.question_id))
        safe, egress, ingress = await screen(db, a, b, row.body)
        if (
            safe != row.body
            or digest(safe) != row.body_digest
            or (egress, ingress) != (row.outgoing_policy, row.incoming_policy)
        ):
            raise deny()
        if row.question_id:
            wanted.add(row.question_id)
        wanted.update(dependencies(rows, row.sender_id, row))
    if wanted:
        raise deny()


async def authorize_conversations(db: AsyncSession, ctx: OrgContext, teams: list[Team]) -> None:
    if not teams:
        return
    from app.authz.organization_execution_gateway import acquire_execution_proof
    from app.models.conversation import Conversation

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
                Team.sequence > 0,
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


async def require_current_context(db: AsyncSession, fence: RunFence) -> None:
    ctx = fence.tenant
    teams = await context_teams(db, ctx, fence.conversation_id)
    try:
        await authorize_conversations(db, ctx, teams)
        for team in teams:
            member = None
            if team.conversation_id != fence.conversation_id:
                member = await db.scalar(
                    select(Task.id).filter_by(
                        **owner(ctx),
                        team_id=team.id,
                        conversation_id=fence.conversation_id,
                        mode="independent",
                    )
                )
                if member is None:
                    raise deny()
            await check_context(db, ctx, team, consumer=member)
    except (ContractError, GateRejected) as exc:
        raise ExecutionPermissionChanged("Team input permission changed") from exc
