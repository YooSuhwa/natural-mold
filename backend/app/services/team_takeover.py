"""Prepare a new, generation-bound lease under the same ordinary chat gateway."""

from contextvars import ContextVar
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select

from app.agent_runtime import prepared_run_inputs
from app.agent_runtime.identity import AgentRunSource
from app.agent_runtime.prepared_run_dispatch import handle_for
from app.agent_runtime.prepared_run_materializer import materialize_prepared_lease
from app.agent_runtime.prepared_run_registry import get_prepared_run_registry
from app.agent_runtime.prepared_run_support import OnceCloser, bounded_cleanup
from app.agent_runtime.runtime_config import PreparedRunBinding, PreparedRunLease
from app.agent_runtime.tool_manifest import stored_manifest
from app.authz.conversation_run_scope import (
    RunConversationTarget,
    RunExecutionTarget,
    lock_executable_run,
)
from app.authz.execution_mode import available, bind_org
from app.authz.org_context import OrgContext
from app.chat_recovery.fence import RunFence, claim_run_owner, fence_for_run
from app.chat_recovery.receipts import blocking_receipt_code
from app.config import settings
from app.credentials.run_resolution import credentials_as_stored
from app.database import tenant_sessions
from app.models.team import Split, Task
from app.models.user import User
from app.services.conversation_run_prepared_denied_recovery import locked_orphan_lease_missing
from app.services.conversation_run_queue_worker_metadata import queue_current_user
from app.services.execution_contract.identity import digest
from app.services.prepared_conversation_executor import (
    PreparedRunner,
    prepared_executor,
    prepared_run_root,
)
from app.services.prepared_run_adapter import (
    PreparedRunRequest,
    PreparedRunResolver,
    chat_config_resolver,
)
from app.services.prepared_run_decisions import predecided_run
from app.team.access import clock, deny, owner, snapshot
from app.team.context import check_context
from app.team.parking import price
from app.team.runtime import runtime_session
from app.team.split import Launch, checked_result, verify_child_checkpoint
from app.team.split_checkpoint import ANCHOR, anchor_proof, read
from app.team.split_proof import issue, latest, seal, start_digest
from app.team.split_restart import Restart, pending
from app.team.split_wait import blocked


@dataclass(frozen=True)
class Transfer:
    fence: RunFence
    lease: PreparedRunLease
    executor: Any


transfer: ContextVar[Transfer | None] = ContextVar("team_transfer", default=None)


async def rotate(db, run, old, worker, built, anchor):
    marker = run.runtime_materialization_sha256
    lease = built.lease
    head = await read(lease.checkpointer, old, marker, anchor["seed"])
    if (
        anchor_proof(head, old.tenant.tenant_id, run.metadata_json) != anchor["proof"]
        or head.checkpoint != lease.checkpoint_seed.checkpoint_id
        or lease.digest == marker
    ):
        raise deny()
    session = await runtime_session(db, old)
    if not session:
        raise deny()
    team, root = await session.begin(db)
    if (
        team.closed
        or not root.policy.team_parent
        or not root.task.team_parent
        or await blocked(db, root)
    ):
        raise deny()
    await check_context(db, old.tenant, team)
    if await blocking_receipt_code(db, run.id, team_fence=old):
        raise deny()
    rows = (
        await db.scalars(
            select(Split).filter_by(**owner(old.tenant), run_id=run.id).with_for_update()
        )
    ).all()
    if head.target not in {row.id for row in rows}:
        raise deny()
    changes = []
    for row in rows:
        prior = await latest(db, row, marker)
        args = head.starts.get(row.call_id)
        token = built.child_tokens.get(row.path)
        quote = await price(db, team, run, delegated_agent=row.child_agent_id)
        if (
            not token
            or not args
            or row.team_id != team.id
            or prior.generation != old.generation
            or row.arguments_digest
            != start_digest(
                args.get("subagent_type"),
                args.get("description"),
                args.get("await_question", False),
            )
            or row.runtime_digest != digest([token, marker, quote.rate_version])
            or dict(old.child_paths).get(row.path) != row.child_agent_id
        ):
            raise deny()
        item = Launch(
            old,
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
                prior.state != "finished"
                or not row.result
                or not prior.checkpoint
                or row.result_digest != digest([str(row.id), prior.checkpoint, row.result])
                or await verify_child_checkpoint(lease.checkpointer, item, row.result)
                != prior.checkpoint
            ):
                raise deny()
            await checked_result(db, team, root, row, row.result)
        elif row.state == "waiting" and prior.state == "waiting":
            from app.models.team import Message
            from app.team.split_checkpoint import paused_proof

            q = await db.scalar(
                select(Message)
                .join(Task, Task.waiting_for == Message.id)
                .filter(
                    Task.team_id == team.id,
                    Task.delegation_id == item.delegation,
                    Message.sender_id == Task.id,
                    Message.team_id == team.id,
                )
            )
            if (
                not q
                or not q.accepted_at
                or not prior.checkpoint
                or await paused_proof(lease.checkpointer, item, q.id) != prior.checkpoint
            ):
                raise deny()
            item.question = q.id
            item.continuing = True
        elif row.state == "queued" and prior.state == "executing":
            from app.team.split_checkpoint import paused_proof

            if (
                args.get("await_question") is not True
                or not prior.checkpoint
                or await paused_proof(lease.checkpointer, item, None) != prior.checkpoint
            ):
                raise deny()
            item.listen = item.continuing = True
        elif row.state != "queued" or prior.state != "ready" or prior.checkpoint:
            raise deny()
        changes.append((item, row, prior, args, digest([token, lease.digest, quote.rate_version])))
    participants = []
    for task in await db.scalars(
        select(Task).filter_by(team_id=team.id).where(Task.mode != "independent").with_for_update()
    ):
        pins = session.pins[task.id]
        if snapshot(run, pins) != task.runtime_digest:
            raise deny()
        participants.append((task, pins))
    fence = claim_run_owner(run, worker)
    run.recovery_attempts += 1
    run.runtime_materialization_sha256 = lease.digest
    run.runtime_materialized_at = datetime.now(UTC)
    run.metadata_json = {k: v for k, v in run.metadata_json.items() if k != ANCHOR}
    for task, pins in participants:
        task.runtime_digest = snapshot(run, pins)
    for _, _, prior, _, _ in changes:
        prior.state = "revoked"
    await db.flush()
    restart = Restart(fence, lease.token, head.call_id, [])
    for item, row, prior, args, runtime in changes:
        row.runtime_digest = runtime
        fresh = issue(row, fence, lease, None if item.listen else prior.checkpoint)
        if item.continuing and not item.listen:
            fresh.state = "waiting"
            fresh.authority_digest = seal(row, fresh, lease.digest)
        db.add(fresh)
        if row.state in ("queued", "waiting"):
            item.fence = fence
            restart.launches.append((item, args))
    await db.flush()
    return fence, restart


async def prepare(db, run, ctx, user, worker, sessions, anchor):
    from app.agent_runtime.runtime.prompts import recovery_prompt_time

    registry = get_prepared_run_registry()
    resolver = PreparedRunResolver(
        PreparedRunRequest(
            ctx, chat_config_resolver(user, ctx), prepared_run_root(), team_split=True
        )
    )
    with credentials_as_stored(), recovery_prompt_time(run.started_at):
        inputs = await resolver(db, run)
    transient = OnceCloser()
    for closer in inputs.transient_closers:
        transient.add(closer)
    lease = None
    try:
        cfg = resolver.execution_cfg
        if (
            not cfg
            or inputs.mcp_configs
            or not any(t.name == "start_team_task" for t in inputs.tools)
        ):
            raise deny()
        old = fence_for_run(run).with_config(cfg)
        binding = PreparedRunBinding(
            ctx.tenant_id,
            ctx.org_id,
            ctx.user_id,
            run.agent_id,
            run.conversation_id,
            run.id,
            inputs.thread_id,
        )
        paused = []
        for row in await db.scalars(
            select(Split)
            .filter_by(**owner(ctx), run_id=run.id)
            .where(Split.state.in_(("queued", "waiting", "done", "returned")))
            .with_for_update()
        ):
            prior = await latest(db, row, run.runtime_materialization_sha256)
            if row.state == "queued":
                if prior.state == "ready" and not prior.checkpoint:
                    continue
                if prior.state != "executing" or not prior.checkpoint:
                    raise deny()
            elif prior.state not in ("waiting", "finished") or not prior.checkpoint:
                raise deny()
            paused.append(row.namespace)
        built = await materialize_prepared_lease(
            binding,
            inputs,
            paused_namespaces=tuple(paused),
            session_factory=sessions,
            seams=prepared_run_inputs.materializer_seams(),
            tool_manifest=stored_manifest(run.metadata_json),
            prior_materialization=(run.runtime_materialization_sha256, anchor["seed"]),
        )
        lease = built.lease
        await transient()
        fence, restart = await rotate(db, run, old, worker, built, anchor)
        fence = fence.with_config(cfg)
        restart.fence = fence
        for item, _ in restart.launches:
            item.fence = fence
        await db.commit()
        registry.activate(fence.run_id, token=lease.token, digest=lease.digest)
        executor = prepared_executor(
            PreparedRunner(True, False), handle_for(lease), None, cfg, worker
        )
        return Transfer(fence, lease, executor), restart, cfg
    except BaseException:
        await bounded_cleanup(transient, label="transient")
        if lease:
            await bounded_cleanup(lambda: registry.terminalize(lease.binding.run_id), label="lease")
        raise


async def awaiting_user(db, team, run) -> bool:
    from app.authz.execution_access import utc
    from app.models.team import Message

    rows = await db.execute(
        select(Split, Message)
        .join(Task, (Task.team_id == Split.team_id) & (Task.delegation_id == Split.delegation_id))
        .join(
            Message,
            (Message.id == Task.waiting_for)
            & (Message.sender_id == Task.id)
            & (Message.team_id == Task.team_id),
        )
        .where(
            Split.team_id == team.id,
            Split.run_id == run.id,
            Split.state == "waiting",
            Message.source_run_id == run.id,
            Message.decision == "user",
            Message.accepted_at.is_(None),
        )
        .with_for_update()
    )
    now = await clock(db)
    held = False
    for row, question in rows:
        prior = await latest(db, row, run.runtime_materialization_sha256)
        if (
            prior.state != "waiting"
            or not prior.checkpoint
            or not question.reason
            or question.kind != "question"
            or utc(question.expires_at) <= now
        ):
            raise deny()
        held = True
    return held


async def takeover(row, session_factory, worker, stale_before):
    from app.services.conversation_run_worker import start_conversation_run

    ctx = OrgContext(user_id=row.user_id, org_id=row.org_id, tenant_id=row.tenant_id)
    sessions = tenant_sessions(ctx, maker=session_factory)
    target = RunExecutionTarget(
        row.id, RunConversationTarget(row.conversation_id, row.agent_id, ctx)
    )
    async with (
        predecided_run(ctx, row.agent_id, source=AgentRunSource.CHAT, caller_user_id=ctx.user_id),
        sessions() as db,
    ):
        await bind_org(db, ctx.tenant_id, ctx.org_id)
        run = await lock_executable_run(db, target)
        if (
            not run
            or run.status != "running"
            or run.execution_contract_version != 1
            or run.source != "chat"
            or run.run_source != "CHAT"
            or run.cancel_requested_at
            or not locked_orphan_lease_missing(
                run,
                observed_owner=row.worker_instance_id,
                worker_instance_id=worker,
                stale_before=stale_before,
            )
        ):
            return False
        marker = run.runtime_materialization_sha256
        if not marker:
            return False
        fence = fence_for_run(run)
        active = (
            await db.scalars(
                select(Split)
                .filter_by(**owner(ctx), run_id=run.id, state="running")
                .with_for_update()
            )
        ).all()
        if active:
            for entry in active:
                attempt = await latest(db, entry, marker)
                entry.state = attempt.state = "review"
                attempt.authority_digest = seal(entry, attempt, marker)
            await db.commit()
            return False
        anchor = (run.metadata_json or {}).get(ANCHOR)
        if (
            not anchor
            or run.recovery_attempts
            or run.recovery_attempts >= settings.chat_run_recovery_max_attempts
            or not available(ctx.tenant_id, ctx.org_id)
        ):
            return False
        session = await runtime_session(db, fence)
        if not session:
            return False
        from app.team.access import lock_team, resolve, stored_pins

        team = await lock_team(db, ctx, session.team_id, fence)
        root = await resolve(
            db, team, session.task_id, await stored_pins(db, ctx, team, session.task_id), "send"
        )
        if await blocked(db, root) or await awaiting_user(db, team, run):
            return True
        account = await db.get(User, row.user_id)
        if not account or not account.is_active:
            return False
        user = queue_current_user(account)
        grant, restart, cfg = await prepare(db, run, ctx, user, worker, sessions, anchor)
    token = transfer.set(grant)
    pending_token = pending.set(restart)
    try:
        await start_conversation_run(
            run_id=row.id,
            conversation_id=row.conversation_id,
            cfg=cfg,
            user=user,
            input_payload=None,
            moldy_source="recovery",
            executor_fn=grant.executor,
            recovery_fence=grant.fence,
        )
        return True
    except BaseException:
        from app.services.prepared_lease_cleanup import abandon_activated_lease

        await abandon_activated_lease(target, grant.lease.digest)
        raise
    finally:
        pending.reset(pending_token)
        transfer.reset(token)
