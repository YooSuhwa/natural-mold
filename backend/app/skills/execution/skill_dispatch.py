"""Consume one plan in the worker generation which actually dispatches the tool."""

from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_access import Pins, utc
from app.chat_recovery.fence import current_run_fence, open_run_session
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings
from app.models.conversation_run import ConversationRunToolReceipt as Receipt
from app.models.execution_contract import Attempt, Effect, ExecutionRequest, Participant
from app.models.skill_execution import SkillPlan, SkillPlanRun
from app.services.execution_contract.effects import (
    Claim,
    Intent,
    _authorize_claim,
    _claim_locked,
    plan_effect,
)
from app.services.execution_contract.identity import ContractError
from app.skills.execution import execution_plans as p


@dataclass
class Publication:
    db: AsyncSession
    proof: tuple | None = None

    async def authorize(self, fence):
        actor, _, epoch = await p.authorize(self.db, fence, "publish")
        self.proof = (self.db.sync_session.get_transaction(), actor, epoch)


@dataclass(frozen=True)
class Dispatch:
    request_id: UUID
    plan_id: UUID
    call_id: str
    plan_digest: str
    name: str
    args: dict
    ctx: object
    target: p.Target
    payment: tuple[UUID, Claim] | None = None
    stage: p.Path | None = None
    publication: Publication | None = None


_current: ContextVar[Dispatch | None] = ContextVar("skill_dispatch", default=None)


def active() -> Dispatch | None:
    return _current.get()


def guarded(fence, call) -> bool:
    return bool(
        fence
        and fence.contract_version == 1
        and fence.skill_policy_mode == "enforce"
        and call.tool_name in p.MANAGED
        and not call.invocation_id
    )


async def verify_decision(db, plan, run_id):
    from app.models.approval_request import ApprovalRequest
    from app.models.skill_execution import SkillAction

    link = (
        await db.execute(
            select(ApprovalRequest, SkillAction.position)
            .join(SkillAction, SkillAction.approval_id == ApprovalRequest.id)
            .where(
                SkillAction.plan_id == plan.plan_id,
                SkillAction.plan_digest == plan.plan_digest,
                ApprovalRequest.resumed_run_id.in_(
                    select(SkillPlanRun.run_id).where(
                        SkillPlanRun.plan_id == plan.plan_id, SkillPlanRun.call_id == plan.call_id
                    )
                ),
                ApprovalRequest.resumed_run_id == run_id
                if run_id
                else ApprovalRequest.resumed_run_id.is_not(None),
                ApprovalRequest.tenant_id == plan.tenant_id,
                ApprovalRequest.org_id == plan.org_id,
                ApprovalRequest.conversation_id == plan.conversation_id,
                ApprovalRequest.subject_user_id == plan.user_id,
                ApprovalRequest.decider_user_id == plan.user_id,
                ApprovalRequest.decided_by == plan.user_id,
                ApprovalRequest.status.in_(("approved", "edited")),
                ApprovalRequest.source == "chat",
            )
            .execution_options(populate_existing=True)
        )
    ).one_or_none()
    p.require(link, "approval_required")
    row, index = link
    p.require(
        row.decisions
        and len(row.actions) == len(row.decisions)
        and 0 <= index < len(row.actions)
        and row.decisions[index] == "approve"
        and row.actions[index].get("name") == plan.plan["call"][1]
        and utc(row.expires_at) > datetime.now(UTC),
        "approval_required",
    )
    if plan.plan["quote"]:
        from app.skills.execution.skill_images import preview

        expected = await preview(db, plan.plan["quote"], plan.expires_at)
        p.require(
            row.actions[index].get("cost_required") is True
            and row.actions[index].get("cost_preview") == {**expected, "action_index": index},
            "approval_required",
        )


async def verify_image_consent(db, plan):
    from app.models.skill_execution import ImageBatch
    from app.skills.execution.skill_images import consent_digest, items

    quote = plan.plan["quote"]
    batch = await db.get_one(
        ImageBatch, UUID(quote["batch_id"]), with_for_update=True, populate_existing=True
    )
    group = await items(db, batch)
    p.require(
        batch.state in ("approved", "closed")
        and batch.request_id == plan.request_id
        and batch.path_id == plan.path_id
        and utc(batch.expires_at) > datetime.now(UTC)
        and group
        and group[0].plan_id
        and [i.fingerprint for i in group] == quote["items"]
        and any(
            i.plan_id == plan.plan_id
            and str(i.item_id) == quote["item_id"]
            and i.state in ("bound", "sent")
            for i in group
        ),
        "approval_required",
    )
    first = await db.get_one(SkillPlan, group[0].plan_id, populate_existing=True)
    p.require(
        first.plan_digest == p.digest(first.plan)
        and first.plan["quote"]["batch_id"] == quote["batch_id"]
        and first.plan["quote"]["items"] == quote["items"]
        and first.plan["policy"] == plan.plan["policy"]
        and first.decision == first.plan["decision"]
        and utc(first.expires_at) > datetime.now(UTC)
        and (first.plan_id == plan.plan_id or first.state == "completed"),
        "approval_required",
    )
    if first.decision == "ASK":
        p.require(batch.consent == first.plan_digest, "approval_required")
        if first.plan_id != plan.plan_id:
            await verify_decision(db, first, None)
    else:
        p.require(
            first.decision == "AUTO" and batch.consent == consent_digest(batch, group),
            "approval_required",
        )


async def check(db, fence, actor, plan, name, args, ctx, *, action="send"):
    p.verify(plan, args, name)
    p.require(settings.skill_policy_mode == "enforce", "policy_blocked")
    p.require(
        utc(plan.expires_at) > datetime.now(UTC),
        "quote_expired" if plan.plan["quote"] else "scope_changed",
    )
    p.require(
        plan.plan["policy"][0] == actor.policy_version
        and plan.plan["policy"][2] == await p.policy_key(db, fence.tenant.tenant_id),
        "policy_changed",
    )
    p.require(
        plan.decision == "ASK"
        or (plan.decision == "AUTO" and (settings.skill_internal_auto or plan.plan["quote"]))
    )
    if plan.decision == "ASK":
        await verify_decision(db, plan, fence.run_id)
    else:
        saved = await p.saved_policy(db, fence)
        snapshot = await db.scalar(
            select(p.SkillPolicySnapshot).filter_by(
                **p.scope(fence),
                snapshot_id=plan.snapshot_id,
                policy_version=p.digest(plan.plan["policy"]),
            )
        )
        p.require(
            saved
            and saved.policy_hash == actor.policy_version
            and snapshot
            and snapshot.origin in ("default", "explicit"),
            "policy_changed",
        )
    if plan.plan["quote"]:
        await verify_image_consent(db, plan)
    target = await p.resolve(db, fence, actor, name, args, ctx, action=action, plan=plan)
    p.require(
        target.evidence == plan.plan["target"], "quote_expired" if target.image else "scope_changed"
    )
    return target


async def claim(db, fence, call, args, ctx, lookup):
    actor = (
        await db.scalars(
            select(Participant).filter_by(
                run_id=fence.run_id,
                tenant_id=fence.tenant.tenant_id,
                org_id=fence.tenant.org_id,
                parent_path_id=None,
            )
        )
    ).one()
    req = await db.get_one(ExecutionRequest, actor.request_id)
    p.require(
        actor.credential_subject_user_id == fence.tenant.user_id
        and req.conversation_id == fence.conversation_id
    )
    plan = await db.scalar(
        select(SkillPlan).filter_by(
            **p.scope(fence), request_id=req.request_id, path_id=actor.path_id, call_id=call.call_id
        )
    )
    p.require(
        plan and lookup == [str(plan.plan_id), plan.plan_digest],
        "plan_missing" if not plan or not lookup else "plan_changed",
    )
    recover = plan.state == "dispatching" and bool(plan.plan.get("quote"))
    p.require(plan.state == "approved" or recover)
    if plan.decision == "ASK":
        p.require(await db.get(SkillPlanRun, (fence.run_id, plan.plan_id)))
    p.verify(plan, args, call.tool_name)
    bound = tuple((UUID(key), revision) for key, revision in plan.plan["target"]["connection"])
    pins = Pins(
        fence.tenant,
        (*fence.credentials, *bound),
        policy_epoch=plan.plan["policy"][1],
        plan_digest=plan.plan_digest,
        approved_digest=plan.plan_digest,
        approval_until=utc(plan.expires_at),
    )
    if plan.plan["quote"]:
        p.require(utc(plan.expires_at) > datetime.now(UTC), "quote_expired")
    owner = await _authorize_claim(db, fence, pins, call)
    p.require(actor.participant_id == owner.participant_id)
    locked = await p.load(db, fence, owner, call.call_id)
    p.require(
        locked
        and locked.state == ("dispatching" if recover else "approved")
        and locked.plan_digest == pins.plan_digest
    )
    target = await check(
        db,
        fence,
        owner,
        locked,
        call.tool_name,
        args,
        ctx,
        action="resume" if fence.resume_parent else "send",
    )
    p.require(target.credentials == bound)
    if recover:
        from app.skills.execution.skill_images import payment_for_recovery

        receipt = await db.get(Receipt, (fence.run_id, call.storage_id))
        p.require(
            target.image
            and receipt
            and receipt.status == "started"
            and receipt.owner_generation == fence.generation
            and receipt.arguments_sha256 == call.arguments_sha256
            and receipt.tool_name == call.tool_name
        )
        payment = await payment_for_recovery(db, fence, locked, target.image)
        return Dispatch(
            plan.request_id,
            plan.plan_id,
            call.call_id,
            plan.plan_digest,
            call.tool_name,
            args,
            ctx,
            target,
            payment,
        )
    runner = target.evidence.get("runner")
    if runner and runner[0] in {"bundled_document", "isolated_script"}:
        from app.skills.execution.skill_adapters.isolated import require_engine

        await require_engine(runner[2])
    intent = Intent(
        call.call_id,
        plan.slot,
        "destructive" if plan.decision == "ASK" else "tool",
        call.logical_digest or call.arguments_sha256,
        plan.plan_digest,
        "none",
        str(plan.plan_id),
    )
    effect = await plan_effect(db, actor, intent)
    result = await _claim_locked(
        db, owner, effect.effect_id, fence, plan.plan_digest, pins, call, False
    )
    p.require(result.send)
    payment = None
    if target.image:
        from app.skills.execution.skill_images import _reserve_authorized

        payment = await _reserve_authorized(db, fence, actor, locked, target.image, pins)
    if not await db.get(SkillPlanRun, (fence.run_id, plan.plan_id)):
        db.add(
            SkillPlanRun(
                **p.scope(fence), run_id=fence.run_id, plan_id=plan.plan_id, call_id=call.call_id
            )
        )
    locked.state = "dispatching"
    dispatch = Dispatch(
        plan.request_id,
        plan.plan_id,
        call.call_id,
        plan.plan_digest,
        call.tool_name,
        args,
        ctx,
        target,
        payment,
    )
    await db.commit()
    return dispatch


async def recheck():
    fence = current_run_fence()
    job = active()
    if not job:
        return
    if not fence:
        raise ToolRecoveryBlocked("skill_plan_missing")
    async with open_run_session(fence) as db:
        await recheck_locked(db, fence, job)


async def recheck_locked(db, fence, job):
    actor, _, epoch = await p.authorize(db, fence, "send", job.target.credentials)
    plan = await p.load(db, fence, actor, job.call_id)
    p.require(
        plan
        and plan.state == "dispatching"
        and plan.plan_digest == job.plan_digest
        and plan.plan["policy"][1] == epoch
    )
    await check(db, fence, actor, plan, job.name, job.args, job.ctx)


def confirmed():
    """Only the original, completed effect may supply a result. No new send."""
    return (
        select(Receipt)
        .join(
            Attempt,
            (Attempt.run_id == Receipt.run_id) & (Attempt.storage_id == Receipt.tool_call_id),
        )
        .join(Effect, Effect.effect_id == Attempt.effect_id)
        .join(
            SkillPlan,
            (SkillPlan.request_id == Effect.request_id)
            & (SkillPlan.path_id == Effect.path_id)
            & (SkillPlan.slot == Effect.slot_key)
            & (SkillPlan.call_id == Effect.call_id)
            & (SkillPlan.plan_digest == Effect.plan_digest),
        )
        .where(
            Attempt.outcome == "completed",
            Attempt.ended_at.is_not(None),
            Attempt.owner_generation == Receipt.owner_generation,
            Receipt.status == "completed",
            SkillPlan.state == "completed",
            Effect.state == "completed",
            Receipt.tool_name.in_(p.MANAGED),
            Effect.call_id == Receipt.tool_call_id,
            Effect.tenant_id == SkillPlan.tenant_id,
            Effect.org_id == SkillPlan.org_id,
        )
    )


async def can_restore(db, run_id, call_id):
    receipt = await db.scalar(
        confirmed().where(Receipt.run_id == run_id, Receipt.tool_call_id == call_id)
    )
    return bool(receipt and isinstance(receipt.result_json, dict))


async def invoke(fence, call, request, handler):
    from app.agent_runtime.recovery_tool_middleware import _replayed

    args = request.tool_call["args"]
    ctx = getattr(request.tool, "_plan_context", None)
    try:
        async with open_run_session(fence) as db:
            actor, _, _ = await p.authorize(db, fence, "read")
            plan = await p.load(db, fence, actor, call.call_id)
            lookup = request.state.get("skill_plans", {}).get(call.call_id)
            p.require(
                plan and lookup == [str(plan.plan_id), plan.plan_digest],
                "plan_missing" if not plan or not lookup else "plan_changed",
            )
            p.verify(plan, args, call.tool_name)
            if plan.state == "completed":
                receipt = await db.scalar(
                    confirmed().where(
                        SkillPlan.plan_id == plan.plan_id,
                        Receipt.tool_name == call.tool_name,
                        Effect.args_digest == (call.logical_digest or call.arguments_sha256),
                    )
                )
                if not receipt or not isinstance(receipt.result_json, dict):
                    raise ToolRecoveryBlocked("tool_result_unavailable")
                return _replayed(replace(call, read_only=True), receipt.result_json)
        from tempfile import TemporaryDirectory

        from app.services.artifact_storage import ArtifactStorageBackendUnavailableError

        for retry in (False, True):
            async with open_run_session(fence) as db:
                job = await claim(db, fence, call, args, ctx, lookup)

            if retry:
                p.require(job.payment and not job.payment[1].send)
            try:
                with TemporaryDirectory() as stage:
                    async with open_run_session(fence) as db:
                        return await run_claimed(
                            fence,
                            call,
                            request,
                            handler,
                            replace(
                                job,
                                stage=p.Path(stage),
                                publication=Publication(db)
                                if job.name == "export_saved_pdf"
                                else None,
                            ),
                            db,
                        )
            except (OSError, ArtifactStorageBackendUnavailableError, ContractError) as exc:
                if isinstance(exc, ContractError) and exc.code != "save_pending":
                    raise
                if job.payment and (retry or not job.payment[1].send):
                    async with open_run_session(fence) as recovery_db:
                        from app.models.skill_execution import SkillCost

                        paid = await recovery_db.get(SkillCost, job.payment[0])
                        if paid and paid.receipt:
                            raise ContractError("save_pending") from None
                if retry or not job.payment or not job.payment[1].send:
                    raise
        raise ToolRecoveryBlocked("tool_result_unavailable")
    except (ContractError, OSError, ValueError, TypeError, KeyError) as exc:
        from app.skills.execution.skill_errors import public_code

        raise ToolRecoveryBlocked(
            public_code(exc.code if isinstance(exc, ContractError) else "scope_changed")
        ) from exc


def _saved(thread_id: str, name: str) -> str:
    from app.agent_runtime.skill_executor import picture_note

    return picture_note(thread_id, [name]) + "OUTPUT_FILES: " + name


async def run_claimed(fence, call, request, handler, job, db):
    from app.agent_runtime.recovery_tool_middleware import _stored_result
    from app.skills.execution.skill_publication import publish

    token = _current.set(job)
    try:
        await recheck()
        if job.payment and not job.payment[1].send:
            from langchain_core.messages import ToolMessage

            from app.skills.execution.skill_images import relay

            name = await relay(fence, job, job.stage)
            result = ToolMessage(
                content=_saved(str(fence.conversation_id), name),
                name=job.name,
                tool_call_id=job.call_id,
            )
        else:
            result = await handler(request)
        if getattr(result, "status", None) == "error":
            raise ToolRecoveryBlocked("recovery_effect_unconfirmed")
        from app.chat_recovery.receipts import confirm_locked
        from app.services.execution_contract.effects import complete_tool

        failed = str(getattr(result, "content", "")).startswith(
            ("Error:", "PDF를 저장하지 못했습니다")
        )
        if job.publication and not failed:
            p.require(job.publication.proof)
            txn, actor, epoch = job.publication.proof
            p.require(txn and txn is db.sync_session.get_transaction() and txn.is_active)
            from app.chat_recovery.fence import lock_run_fence

            await lock_run_fence(db, fence)
        else:
            if job.publication:
                await db.rollback()
            actor, _, epoch = await p.authorize(db, fence, "publish", job.target.credentials)
        plan = await p.load(db, fence, actor, job.call_id)
        p.require(plan and plan.state == "dispatching" and plan.plan_digest == job.plan_digest)
        plan.state = "failed" if failed else "completed"
        if plan.state == "completed":
            p.require(plan.plan["policy"][1] == epoch)
            await check(db, fence, actor, plan, job.name, job.args, job.ctx, action="publish")
            await publish(db, fence, job, result.content)
        cached = (
            _stored_result(replace(call, read_only=True), result)
            if plan.state == "completed"
            else None
        )
        outcome = "tool_error" if failed else "success"
        await confirm_locked(db, fence, call, cached, "completed", outcome=outcome)
        await complete_tool(db, fence, call, "completed")
        await db.commit()
        return result
    finally:
        _current.reset(token)


async def execute(ctx, directory, command):
    from app.skills.execution.skill_adapters import isolated

    job = active()
    if not job:
        raise ToolRecoveryBlocked("skill_plan_missing")
    p.require(job.ctx is ctx and job.args == {"command": command, "skill_directory": directory})
    await recheck()
    target = job.target
    adapter = target.evidence["runner"][0]
    slug = p.Path(directory).name
    root = job.stage
    if root is None:
        raise ToolRecoveryBlocked("skill_plan_missing")
    if adapter == "studio":
        import json

        reply = await ctx.studio_publishers[slug](root, ctx.goal_sandbox_run_id, target.argv[3])
        if reply.startswith("Error:"):
            return reply
        data = json.loads(reply)
        return reply + ("\n\nOUTPUT_FILES: " + data["file"] if data["published"] else "")
    if adapter == "diagram":
        from tempfile import TemporaryDirectory

        from app.marketplace.diagram_export import export_png

        with TemporaryDirectory() as tmp:
            if not target.files:
                raise ContractError("tree_changed")
            isolated.stage(p.Path(tmp), target.files)
            args = [target.argv[2], str(root / p.Path(target.argv[3]).name), "2"]
            result = await export_png(p.Path(tmp), root, args)
        if result.startswith("Error:"):
            return result
    elif adapter == "verified_document":
        from app.skills.execution.skill_adapters import verified_document

        result = await verified_document.run(target, root, ctx)
        if result.startswith("Error:"):
            return result
    elif adapter == "image":
        from app.skills.execution.skill_images import relay

        result = await relay(current_run_fence(), job, root)
    else:
        if adapter == "bundled_document":
            from app.skills.execution.skill_adapters import bundled_documents

            result = await bundled_documents.run(target, root, directory=ctx.output_dir)
        else:
            result = await isolated.run(current_run_fence(), target, root)
    return _saved(ctx.thread_id, result) if result else "스킬 실행을 마쳤습니다."
