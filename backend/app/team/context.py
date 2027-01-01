"""Prove the transitive input history using immutable sequence and consumption records."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.scoping import same_private_scope
from app.chat_recovery.fence import (
    ExecutionAuthorityUnavailable,
    ExecutionPermissionChanged,
    RunFence,
)
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.policy import GatePolicy, current_web_ingress_policy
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
            raise deny(held=row.state == "inflight")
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


async def _messages(db: AsyncSession, ctx: OrgContext, team: Team) -> list[Message]:
    """Every message of ``team`` in its order. One that is missing leaves nothing to prove."""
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
    return rows


async def _member(
    db: AsyncSession, ctx: OrgContext, team: Team, task_id: UUID, without: frozenset[UUID]
) -> Bound:
    """One whose words are read again here, which takes its rights and not what it ran with."""
    pins = await stored_pins(db, ctx, team, task_id)
    return await resolve(db, team, task_id, pins, "publish", without=without, again=True)


class _Reads:
    """Whether single messages of a team may be read now. Members are looked up only once."""

    def __init__(
        self,
        db: AsyncSession,
        ctx: OrgContext,
        team: Team,
        rules: GatePolicy | None,
        run: RunFence | None,
        without: frozenset[UUID],
    ):
        self.db, self.ctx, self.team, self.rules = db, ctx, team, rules
        self.without = without
        self.version = rules.version if rules else ""
        self.passed = run.passed if run else set()
        self.actors: dict[UUID, Bound] = {}
        self._ran: set[tuple[UUID, UUID]] = set()

    async def require(self, row: Message) -> None:
        from app.team.independent import same_member

        db, team, actors = self.db, self.team, self.actors
        if row.consuming_run_id and row.state in ("review", "canceled", "expired"):
            raise deny()
        for tid in (row.sender_id, row.recipient_id):
            if tid not in actors:
                actors[tid] = await _member(db, self.ctx, team, tid, self.without)
        a, b = actors[row.sender_id], actors[row.recipient_id]
        for member, run in ((a, row.source_run_id), (b, row.consuming_run_id)):
            if run and (member.task.id, run) not in self._ran:
                if not await same_member(db, member, run):
                    raise deny()
                self._ran.add((member.task.id, run))
        pair(a, b, answer=bool(row.question_id))
        if digest(row.body) != row.body_digest:
            raise deny()
        known = (self.version, row.id)
        if known not in self.passed:
            if (await screen(db, a, b, row.body, self.rules))[0] != row.body:
                raise deny()
            self.passed.add(known)


async def check_context(
    db: AsyncSession,
    ctx: OrgContext,
    team: Team,
    *,
    sender: UUID | None = None,
    before: Message | None = None,
    consumer: UUID | None = None,
    active: RunFence | None = None,
    without: frozenset[UUID] = frozenset(),
) -> dict[UUID, Bound]:
    """The members behind the messages that were proved, by task.

    ``without``: what the chat leaves out (``withdrawn``). Nothing that is left may rest on it.
    """
    if not consumer:
        await returned_outputs(db, ctx, team, without)
    rows = await _messages(db, ctx, team)
    wanted = (
        dependencies(rows, sender, before)
        if sender
        else {
            m.id
            for m in rows
            if m.consuming_run_id
            and (not consumer or m.recipient_id == consumer)
            and m.id not in without
        }
    )
    batch = (
        await pending_inputs(db, team, rows, active)
        if active and sender is None and consumer is None
        else frozenset()
    )
    rules = await current_web_ingress_policy(db, team.tenant_id) if wanted else None
    reads = _Reads(db, ctx, team, rules, active, without)
    for row in reversed(rows):
        if row.id not in wanted:
            continue
        wanted.remove(row.id)
        if row.id in without:
            raise deny()
        await reads.require(row)
        if row.question_id:
            wanted.add(row.question_id)
        wanted.update(dependencies(rows, row.sender_id, row, batch=batch))
    if wanted:
        raise deny()
    return reads.actors


async def unreadable(
    db: AsyncSession,
    ctx: OrgContext,
    team: Team,
    without: frozenset[UUID] = frozenset(),
    *,
    active: RunFence | None = None,
) -> list[Team | Message | Split]:
    """What was read in ``team`` and may not be read any more: the messages, what rests on them,
    and the results of the members that read them. ``team`` itself if nothing can be told.

    An authority or a filter that does not answer now raises: that takes no right away.
    """
    await authorize_conversations(db, ctx, [team])
    try:
        rows = await _messages(db, ctx, team)
    except ContractError:
        return [team]
    bad = set(without)
    rules = await current_web_ingress_policy(db, team.tenant_id)
    reads = _Reads(db, ctx, team, rules, active, without)
    asked = {row.question_id for row in rows if row.consuming_run_id}
    for row in rows:
        if not row.consuming_run_id and row.id not in asked:
            continue
        try:
            if bad & dependencies(rows, row.sender_id, row):
                raise deny()
            await reads.require(row)
        except (ContractError, GateRejected) as exc:
            _require_an_answer(exc)
            bad.add(row.id)
    read = [row for row in rows if row.consuming_run_id and row.id in bad]
    tainted = {row.recipient_id for row in read}
    found: list[Team | Message | Split] = [row for row in read if row.id not in without]
    root = None
    for split in await _returned(db, ctx, team):
        if split.id in without:
            continue
        try:
            root = root or await _root(db, ctx, team, without)
            if await _output_member(db, ctx, team, root, split, without) in tainted:
                raise deny()
        except (ContractError, GateRejected) as exc:
            _require_an_answer(exc)
            found.append(split)
    return found


def _require_an_answer(exc: ContractError | GateRejected) -> None:
    unknown = exc.retryable if isinstance(exc, ContractError) else exc.status >= 500
    if unknown:
        raise exc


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


async def _in_use(
    db: AsyncSession, conversation_id: UUID, teams: list[Team], without: frozenset[UUID]
) -> list[Team]:
    """The teams that this chat still goes on with: they work, or something they said stays."""
    read = select(Message.team_id).where(
        Message.consuming_run_id.is_not(None), Message.id.not_in(without)
    )
    returned = select(Split.team_id).where(Split.state == "returned", Split.id.not_in(without))
    known = select(func.count()).where(Message.team_id == Team.id).scalar_subquery()
    ids = set(
        await db.scalars(
            select(Team.id).where(
                Team.id.in_([team.id for team in teams]),
                Team.id.not_in(without),
                or_(
                    Team.closed.is_(False),
                    Team.conversation_id != conversation_id,
                    Team.id.in_(read),
                    Team.id.in_(returned),
                    Team.sequence != known,
                ),
            )
        )
    )
    return [team for team in teams if team.id in ids]


async def require_current_context(
    db: AsyncSession, fence: RunFence, *, child: bool = False
) -> None:
    try:
        readable = await can_read_thread(
            db,
            fence.tenant,
            fence.conversation_id,
            child=child,
            active=fence,
            without=fence.withdrawn,
        )
    except GateRejected as exc:
        raise ExecutionAuthorityUnavailable("Chat sources cannot be checked now") from exc
    if not readable:
        raise ExecutionPermissionChanged("Team input permission changed")


async def _returned(db: AsyncSession, ctx: OrgContext, team: Team) -> Sequence[Split]:
    return (
        await db.scalars(
            select(Split)
            .filter_by(**owner(ctx), team_id=team.id, state="returned")
            .execution_options(populate_existing=True)
        )
    ).all()


async def returned_outputs(
    db: AsyncSession, ctx: OrgContext, team: Team, without: frozenset[UUID] = frozenset()
) -> None:
    entries = [row for row in await _returned(db, ctx, team) if row.id not in without]
    if not entries:
        return
    root = await _root(db, ctx, team, without)
    for row in entries:
        await _output_member(db, ctx, team, root, row, without)


async def _root(db: AsyncSession, ctx: OrgContext, team: Team, without: frozenset[UUID]) -> Bound:
    root_id = await db.scalar(select(Task.id).filter_by(**owner(ctx), team_id=team.id, mode="root"))
    if not root_id:
        raise deny()
    return await _member(db, ctx, team, root_id, without)


async def _output_member(
    db: AsyncSession,
    ctx: OrgContext,
    team: Team,
    root: Bound,
    row: Split,
    without: frozenset[UUID],
) -> UUID:
    """The member whose result ``row`` gave back, which may still be read."""
    from app.models.team import SplitAttempt
    from app.team.split_proof import seal

    marker = root.run.runtime_materialization_sha256
    attempt = await db.scalar(
        select(SplitAttempt)
        .filter_by(**owner(ctx), invocation_id=row.id)
        .order_by(SplitAttempt.generation.desc())
        .limit(1)
        .execution_options(populate_existing=True)
    )
    tid = await db.scalar(
        select(Task.id).filter_by(**owner(ctx), team_id=team.id, delegation_id=row.delegation_id)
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
    source = await _member(db, ctx, team, tid, without)
    pair(source, root)
    if (
        source.run.id != row.run_id
        or (source.task.mode == "dynamic") != (row.child_agent_id is None)
        or (row.child_agent_id and row.child_agent_id != source.participant.actor_agent_id)
        or (await screen(db, source, root, row.result))[0] != row.result
    ):
        raise deny()
    return tid


async def can_read_thread(
    db: AsyncSession,
    ctx: OrgContext,
    conversation_id: UUID,
    *,
    public: bool = False,
    child: bool = False,
    active: RunFence | None = None,
    without: frozenset[UUID] | None = None,
) -> bool:
    """A public reader cannot establish a private participant's grants. ``without``: what the
    reader leaves out (``withdrawn``)."""
    teams = await context_teams(db, ctx, conversation_id)
    if teams and (active or without is not None):
        teams = await _in_use(db, conversation_id, teams, without or frozenset())
    from app.team.sources import authorized

    if (public and teams) or not await authorized(
        db,
        ctx,
        conversation_id,
        private=not (public or child),
        inputs=bool(teams) or child,
        without=without or (),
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
            await check_context(
                db, ctx, team, consumer=member, active=active, without=without or frozenset()
            )
        return True
    except (ContractError, GateRejected, ExecutionProofError):
        return False


async def require_derived_read(
    db: AsyncSession, row: Conversation, *, without: frozenset[UUID] | None = None
) -> None:
    """``without``: what the reader does not show (``returned_turns.shown_turns``)."""
    if row.memory_external_content_at is None:
        return
    from app.error_codes import conversation_not_found

    if not row.org_id or not await can_read_thread(
        db,
        OrgContext(org_id=row.org_id, tenant_id=row.tenant_id, user_id=row.user_id),
        row.id,
        without=without,
    ):
        raise conversation_not_found()
