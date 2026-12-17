"""Consume one plan in the worker generation which actually dispatches the tool."""

from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select

from app.agent_runtime import execution_plans as p
from app.authz.execution_access import Pins, utc
from app.chat_recovery.fence import current_run_fence, open_run_session
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings
from app.models.conversation_run import ConversationRunToolReceipt as Receipt
from app.models.execution_contract import Attempt, Effect, ExecutionRequest, Participant
from app.models.skill_execution import SkillPlan, SkillPlanRun
from app.services.execution_contract.effects import (
    Intent,
    _authorize_claim,
    _claim_locked,
    plan_effect,
)
from app.services.execution_contract.identity import ContractError


@dataclass(frozen=True)
class Dispatch:
    plan_id: UUID
    call_id: str
    plan_digest: str
    name: str
    args: dict
    ctx: object
    target: p.Target
    payment: object | None = None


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


async def check(db, fence, actor, plan, name, args, ctx):
    p.verify(plan, args, name)
    p.require(settings.skill_policy_mode == "enforce" and utc(plan.expires_at) > datetime.now(UTC))
    p.require(
        plan.plan["policy"][0] == actor.policy_version
        and plan.plan["policy"][2] == await p.policy_key(db, fence)
    )
    p.require(
        plan.decision == "ASK"
        or (plan.decision == "AUTO" and (settings.skill_internal_auto or plan.plan["quote"]))
    )
    target = await p.resolve(db, fence, actor, name, args, ctx)
    p.require(target.evidence == plan.plan["target"])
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
    p.require(plan and lookup == [str(plan.plan_id), plan.plan_digest] and plan.state == "approved")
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
    owner = await _authorize_claim(db, fence, pins, call)
    p.require(actor.participant_id == owner.participant_id)
    locked = await p.load(db, fence, owner, call.call_id)
    p.require(locked and locked.state == "approved" and locked.plan_digest == pins.plan_digest)
    target = await check(db, fence, owner, locked, call.tool_name, args, ctx)
    p.require(target.credentials == bound)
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
        from app.agent_runtime.skill_images import _reserve_authorized

        payment = await _reserve_authorized(db, fence, actor, locked, target.image, pins)
    if not await db.get(SkillPlanRun, (fence.run_id, plan.plan_id)):
        db.add(
            SkillPlanRun(
                **p.scope(fence), run_id=fence.run_id, plan_id=plan.plan_id, call_id=call.call_id
            )
        )
    locked.state = "dispatching"
    dispatch = Dispatch(
        plan.plan_id, call.call_id, plan.plan_digest, call.tool_name, args, ctx, target, payment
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
    from app.agent_runtime.recovery_tool_middleware import _replayed, _stored_result

    args = request.tool_call["args"]
    ctx = getattr(request.tool, "_plan_context", None)
    try:
        async with open_run_session(fence) as db:
            actor, _, _ = await p.authorize(db, fence, "read")
            plan = await p.load(db, fence, actor, call.call_id)
            lookup = request.state.get("skill_plans", {}).get(call.call_id)
            p.require(plan and lookup == [str(plan.plan_id), plan.plan_digest])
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
        async with open_run_session(fence) as db:
            job = await claim(db, fence, call, args, ctx, lookup)
        token = _current.set(job)
        try:
            await recheck()
            result = await handler(request)
            if getattr(result, "status", None) == "error":
                raise ToolRecoveryBlocked("recovery_effect_unconfirmed")
            from app.chat_recovery.receipts import confirm_locked
            from app.services.execution_contract.effects import complete_tool

            async with open_run_session(fence) as db:
                actor, _, _ = await p.authorize(db, fence, "publish", job.target.credentials)
                plan = await p.load(db, fence, actor, job.call_id)
                p.require(
                    plan and plan.state == "dispatching" and plan.plan_digest == job.plan_digest
                )
                plan.state = (
                    "failed"
                    if str(getattr(result, "content", "")).startswith(
                        ("Error:", "PDF를 저장하지 못했습니다")
                    )
                    else "completed"
                )
                cached = (
                    _stored_result(replace(call, read_only=True), result)
                    if plan.state == "completed"
                    else None
                )
                await confirm_locked(db, fence, call, cached, "completed")
                await complete_tool(db, fence, call, "completed")
                await db.commit()
            return result
        finally:
            _current.reset(token)
    except (ContractError, OSError, ValueError, TypeError, KeyError) as exc:
        raise ToolRecoveryBlocked("skill_plan_changed") from exc


async def execute(ctx, directory, command):
    from app.agent_runtime.skill_adapters import isolated

    job = active()
    if not job:
        raise ToolRecoveryBlocked("skill_plan_missing")
    p.require(job.ctx is ctx and job.args == {"command": command, "skill_directory": directory})
    await recheck()
    target = job.target
    adapter = target.evidence["runner"][0]
    slug = p.Path(directory).name
    root = ctx.output_dir
    root.mkdir(parents=True, exist_ok=True)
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
    elif adapter == "image":
        from app.agent_runtime.skill_images import relay

        result = await relay(current_run_fence(), job, root)
    else:
        result = await isolated.run(current_run_fence(), target, root)
    return "OUTPUT_FILES: " + result
