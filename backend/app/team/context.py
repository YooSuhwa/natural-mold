"""Prove the transitive input history using immutable sequence and consumption records."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import utc
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import ExecutionPermissionChanged, RunFence
from app.conversation_gate.decisions import GateRejected
from app.models.execution_contract import Participant
from app.models.team import Message, Team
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
        if not before or utc(row.read_at) <= utc(before.created_at):
            wanted.add(row.id)
    return wanted


async def check_context(
    db: AsyncSession,
    ctx: OrgContext,
    team: Team,
    *,
    sender: UUID | None = None,
    before: Message | None = None,
) -> None:
    rows = list(
        await db.scalars(
            select(Message).filter_by(**owner(ctx), team_id=team.id).order_by(Message.sequence)
        )
    )
    if len(rows) != team.sequence or any(row.sequence != n for n, row in enumerate(rows, start=1)):
        raise deny()
    wanted = (
        dependencies(rows, sender, before) if sender else {m.id for m in rows if m.consuming_run_id}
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
        if a.run.id != row.source_run_id or (
            row.consuming_run_id and b.run.id != row.consuming_run_id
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


async def require_current_context(db: AsyncSession, fence: RunFence) -> None:
    ctx = fence.tenant
    team = await db.scalar(
        select(Team)
        .filter_by(**owner(ctx), conversation_id=fence.conversation_id)
        .where(
            Team.request_id.in_(
                select(Participant.request_id).where(Participant.run_id == fence.run_id)
            ),
            select(Message.id)
            .where(Message.team_id == Team.id, Message.consuming_run_id.is_not(None))
            .exists(),
        )
    )
    if not team:
        return
    try:
        await check_context(db, ctx, team)
    except (ContractError, GateRejected) as exc:
        raise ExecutionPermissionChanged("Team input permission changed") from exc
