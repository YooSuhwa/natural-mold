"""Verify assignment receipts without persisting or reconstructing a process lease."""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.runtime_config import PreparedRunLease
from app.chat_recovery.fence import RunFence
from app.chat_recovery.identity import recovery_digest
from app.models.team import Split, SplitAttempt, Team
from app.team.access import Bound, deny, owner


def start_digest(name: str | None, description: str | None, await_question: bool = False) -> str:
    """Preserve the signed arguments of tasks started before peer listening."""
    from app.services.execution_contract.identity import digest

    if not name or not description or type(await_question) is not bool:
        raise deny()
    return digest([name, description, True] if await_question else [name, description])


def token_proof(lease: PreparedRunLease) -> str:
    return recovery_digest(lease.binding.tenant_id, "team-attempt", [lease.token, lease.digest])


def seal(row: Split, attempt: SplitAttempt, marker: str) -> str:
    return recovery_digest(
        row.tenant_id,
        "team-call",
        [
            str(row.org_id),
            str(row.user_id),
            str(row.team_id),
            str(row.id),
            str(row.run_id),
            row.call_id,
            row.namespace,
            row.path,
            str(row.delegation_id),
            str(row.child_agent_id),
            row.runtime_digest,
            row.arguments_digest,
            attempt.generation,
            marker,
            attempt.lease_digest,
            attempt.state,
            attempt.checkpoint,
            row.state,
            row.result_digest,
            row.collected_by,
        ],
    )


def issue(
    row: Split, fence: RunFence, lease: PreparedRunLease, checkpoint: str | None = None
) -> SplitAttempt:
    item = SplitAttempt(
        **owner(fence.tenant),
        invocation_id=row.id,
        generation=fence.generation,
        lease_digest=token_proof(lease),
        state="finished" if checkpoint else "ready",
        checkpoint=checkpoint,
    )
    item.authority_digest = seal(row, item, lease.digest)
    return item


async def newest(db: AsyncSession, row: Split) -> SplitAttempt | None:
    return await db.scalar(
        select(SplitAttempt)
        .filter_by(
            invocation_id=row.id, tenant_id=row.tenant_id, org_id=row.org_id, user_id=row.user_id
        )
        .order_by(SplitAttempt.generation.desc())
        .limit(1)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


async def sign_stop(db: AsyncSession, row: Split) -> None:
    """Sign a task the user stopped. One that lost its permission or time stays unsigned."""
    from app.models.conversation_run import ConversationRun

    attempt = await newest(db, row)
    marker = await db.scalar(
        select(ConversationRun.runtime_materialization_sha256).filter_by(id=row.run_id)
    )
    if attempt and marker:
        attempt.authority_digest = seal(row, attempt, marker)


async def latest(db: AsyncSession, row: Split, marker: str) -> SplitAttempt:
    """The signed attempt of a task. A cancelled task has one only after ``sign_stop``."""
    prior = await newest(db, row)
    if (
        not prior
        or prior.state == "review"
        or (prior.state == "revoked" and row.state != "cancelled")
        or prior.authority_digest != seal(row, prior, marker)
    ):
        raise deny()
    return prior


async def renew(
    db: AsyncSession,
    team: Team,
    root: Bound,
    row: Split,
    previous: SplitAttempt,
    fence: RunFence,
    lease: PreparedRunLease,
) -> SplitAttempt:
    from app.services.execution_contract.identity import digest
    from app.team.parking import price
    from app.team.split import Launch, checked_result, child_checkpoint, dispatch

    if (
        previous.generation >= fence.generation
        or previous.lease_digest == token_proof(lease)
        or row.path not in lease.binding.participant_paths
        or root.run.runtime_materialization_sha256 != lease.digest
    ):
        raise deny()
    item = Launch(
        fence,
        lease,
        team.id,
        row.id,
        row.delegation_id,
        row.path,
        row.namespace,
        row.child_agent_id is None,
        row.call_id,
    )
    if row.state in ("done", "returned"):
        if (
            previous.state != "finished"
            or not previous.checkpoint
            or not row.result
            or row.result_digest != digest([str(row.id), previous.checkpoint, row.result])
        ):
            raise deny()
        await checked_result(db, team, root, row, row.result)
        if await child_checkpoint(item, row.result) != previous.checkpoint:
            raise deny()
    elif row.state == "queued" and previous.state == "ready" and not previous.checkpoint:
        if await db.scalar(
            select(SplitAttempt.id).filter_by(invocation_id=row.id, state="revoked").limit(1)
        ):
            raise deny()
        context = dispatch.get()
        if not context or context.namespace != row.namespace or context.call_id != row.call_id:
            raise deny()
        child = context.children.get(str(context.args.get("subagent_type")))
        quote = await price(db, team, root.run, delegated_agent=row.child_agent_id)
        if (
            not child
            or child.child_id != row.path
            or row.runtime_digest != digest([child.token, lease.digest, quote.rate_version])
            or row.arguments_digest
            != start_digest(
                child.name,
                context.args.get("description"),
                context.args.get("await_question", False),
            )
        ):
            raise deny()
        context.launch = item
    else:
        raise deny()
    previous.state = "revoked"
    await db.flush()
    attempt = issue(row, fence, lease, previous.checkpoint)
    db.add(attempt)
    await db.flush()
    return attempt


async def verify_tool(
    db: AsyncSession,
    team: Team,
    root: Bound,
    fence: RunFence,
    name: str,
    call_id: str,
    result: dict,
) -> None:
    from app.config import settings
    from app.services.execution_contract.identity import digest
    from app.team.lease import current_lease
    from app.team.split import START, checked_result, locked

    marker = root.run.runtime_materialization_sha256
    if (
        root.task.mode != "root"
        or not settings.team_split_enabled
        or not settings.team_messaging_enabled
        or not root.policy.team_parent
        or not root.task.team_parent
        or not marker
        or not root.run.runtime_materialized_at
    ):
        raise deny()
    key = UUID(str(result.get("task_id")))
    if lease := current_lease.get():
        _, _, row, attempt = await locked(db, fence, team.id, key, lease)
    else:
        row = await db.scalar(
            select(Split).filter_by(
                **owner(fence.tenant), run_id=fence.run_id, team_id=team.id, id=key
            )
        )
        if not row:
            raise deny()
        attempt = await latest(db, row, marker)
    if attempt.generation > fence.generation or row.state not in (
        "returned",
        "done",
        "queued",
        "running",
        "waiting",
        "cancelled",
    ):
        raise deny()
    if row.state in ("done", "returned"):
        if (
            not row.result
            or not attempt.checkpoint
            or attempt.state != "finished"
            or row.result_digest != digest([str(row.id), attempt.checkpoint, row.result])
        ):
            raise deny()
        await checked_result(db, team, root, row, row.result)
    status = result.get("status")
    if (row.state == "cancelled") != (status == "stopped"):
        raise deny()
    if name == START:
        if call_id != row.call_id or status != "accepted":
            raise deny()
    elif status == "completed":
        if (
            row.state != "returned"
            or row.collected_by != call_id
            or result.get("result") != row.result
        ):
            raise deny()
    elif status == "already_returned":
        if row.state != "returned" or row.collected_by == call_id or "result" in result:
            raise deny()
    elif status in ("waiting_for_reply", "question_pending"):
        from app.models.team import Message, Task

        q = await db.scalar(
            select(Message)
            .join(Task, Task.id == Message.sender_id)
            .where(
                Message.team_id == team.id,
                Message.id == UUID(str(result.get("question_id"))),
                Message.recipient_id == root.task.id,
                Task.delegation_id == row.delegation_id
                if status == "waiting_for_reply"
                else Task.team_id == team.id,
            )
        )
        if not q or q.decision not in ("open", "reply", "decision", "user", "skip"):
            raise deny()
    elif status != "stopped":
        raise deny()
