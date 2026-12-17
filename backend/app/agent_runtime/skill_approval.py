"""Bind SDK interrupts to the immutable server plan, including after a graph resume."""

import logging
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

from fastapi import HTTPException
from langchain.agents.middleware import AgentMiddleware, AgentState
from langchain_core.messages import ToolMessage
from sqlalchemy import select

from app.agent_runtime import execution_plans as plans
from app.agent_runtime.runtime.connection_guard import ConnectionGuardMiddleware, _last_step
from app.agent_runtime.runtime.connection_guard_order import (
    APPROVAL_NAME,
    HITL_SLOT,
    GuardedApprovalMiddleware,
    ProtectedApprovalMiddleware,
    _merged,
)
from app.approvals.tool_modes import Decision, ToolApprovalPlan
from app.authz.execution_access import utc
from app.chat_recovery.fence import current_run_fence, open_run_session
from app.chat_recovery.receipts import ToolRecoveryBlocked
from app.config import settings
from app.exceptions import AppError
from app.guardrails.approval import approval_entities
from app.models.skill_execution import SkillAction, SkillPlan, SkillPlanRun
from app.services.document_studio import chat_draft
from app.services.execution_contract.identity import ContractError
from app.tools.keys import part_named, parts_of

logger = logging.getLogger(__name__)


class PlanState(AgentState, total=False):
    skill_plans: dict[str, list[str]]


def enforced(fence):
    return fence and fence.contract_version == 1 and fence.skill_policy_mode == "enforce"


def mandatory(policy, tool, call, rules):
    name, args = call["name"], call["args"]
    reasons = []
    if rules and approval_entities(rules, args):
        reasons.append("sensitive")
    if policy:
        keys = [name, "builtin:" + name]
        part = parts_of(tool).get(part_named(name, args) or "") if tool else None
        if part:
            keys.append(part.key)
        if any(key in policy.legacy_always for key in keys):
            reasons.append("legacy_always")
        for key in keys:
            setting = policy.settings and policy.settings.tools.get(key)
            if setting and (
                setting.mode == "always"
                or (
                    setting.mode == "when"
                    and Decision("when", "tool_when", setting.rule).for_arguments(args) == "ask"
                )
            ):
                reasons.append("explicit_" + setting.mode)
        if policy.company:
            decision = policy.decide(tool or name)
            for result in [decision, *([policy.decide_part(part, tool)] if part else [])]:
                value = result.for_arguments(args)
                plans.require(value != "hidden", "policy_blocked")
                if value == "ask":
                    reasons.append(result.layer)
    return sorted(set(reasons))


class PrepareSkills(AgentMiddleware):
    state_schema = PlanState

    def __init__(self, tools, policy, rules):
        self.bound_tools = {t.name: t for t in tools if hasattr(t, "name")}
        self.policy = policy
        self.rules = rules
        self.ctx = getattr(self.bound_tools.get("execute_in_skill"), "_plan_context", None)

    async def evaluate(self, state, *, preflight=False):
        fence = current_run_fence()
        ai, answered = _last_step(state["messages"])
        if not ai or not fence:
            return None
        done = {m.tool_call_id for m in answered}
        calls = [
            (i, c)
            for i, c in enumerate(ai.tool_calls)
            if c["name"] in plans.MANAGED and c["id"] not in done
        ]
        if not calls:
            return None
        compare = fence.skill_policy_mode == "compare"
        refused = []
        lookup = {}
        async with open_run_session(fence) as db:
            actor, req, epoch = await plans.authorize(db, fence, "prepare")
            company, company_key = await plans.current_policy(db, fence.tenant.tenant_id)
            pinned = self.policy or ToolApprovalPlan(path="chat")
            for index, call in calls:
                try:
                    name = call["name"]
                    tool = self.bound_tools.get(name)
                    plans.require(
                        tool
                        and call["id"]
                        and ai.id
                        and sum(c["id"] == call["id"] for c in ai.tool_calls) == 1
                    )
                    reasons = mandatory(self.policy, tool, call, self.rules)
                    if company and company != pinned.company:
                        live = replace(pinned, company=company)
                        reasons = sorted(set(reasons + mandatory(live, tool, call, None)))
                    with chat_draft.chat(str(fence.conversation_id), state["messages"]):
                        target = await plans.resolve(db, fence, actor, name, call["args"], self.ctx)
                    if compare:
                        logger.info(
                            "skill comparison tool=%s candidate=%s",
                            name,
                            "ASK"
                            if reasons
                            or not settings.skill_internal_auto
                            or not target.trusted
                            or target.image
                            else "AUTO",
                        )
                        continue
                    if preflight:
                        continue
                    async with db.begin_nested():
                        plan = await plans.prepare(
                            db,
                            fence,
                            actor,
                            req,
                            epoch,
                            f"{ai.id}:{index}:0",
                            call,
                            target,
                            reasons,
                            company=company_key,
                            parallel=len(calls) > 1,
                        )
                        lookup[call["id"]] = [str(plan.plan_id), plan.plan_digest]
                except (
                    ContractError,
                    ValueError,
                    TypeError,
                    KeyError,
                    OSError,
                    AppError,
                    HTTPException,
                ) as exc:
                    code = exc.code if isinstance(exc, ContractError) else "invalid_input"
                    if code == "connection_required" and preflight:
                        logger.info("skill decision=CONNECT reason=connection_required")
                        continue
                    logger.info("skill decision=BLOCK reason=%s", code)
                    if not compare:
                        message = {
                            "connection_required": "먼저 사진 서비스에 연결해 주세요.",
                            "engine_unavailable": "이 환경에서는 파일을 안전하게 변환할 수 없어요.",
                            "provider_unavailable": "전송 조건과 요금 한도를 확인할 수 없어요.",
                            "version_conflict": "문서가 바뀌었어요. 최신 버전을 확인해 주세요.",
                            "inspection_missing": "스킬 검사 결과를 확인할 수 없어요.",
                            "inspection_held": "스킬 검사가 끝날 때까지 실행할 수 없어요.",
                            "isolation_failed": "격리된 실행 환경을 준비할 수 없어요.",
                        }.get(code, "실행할 수 없어요. 요청과 권한을 확인해 주세요.")
                        refused.append(
                            ToolMessage(
                                content=message,
                                status="error",
                                name=call["name"],
                                tool_call_id=call["id"],
                            )
                        )
            if not compare and not preflight:
                await db.commit()
        if compare:
            return None
        return {"messages": refused, **({} if preflight else {"skill_plans": lookup})}

    async def aafter_model(self, state, runtime):
        if (fence := current_run_fence()) and fence.skill_policy_mode == "compare":
            try:
                await self.evaluate(state)
            except Exception:
                logger.warning("skill comparison unavailable")
            return None
        return await self.evaluate(state)


class PlannedApproval(GuardedApprovalMiddleware):
    def __init__(self, policy, slot):
        super().__init__(
            interrupt_on={
                **policy,
                **{key: {"allowed_decisions": ["approve", "reject"]} for key in plans.MANAGED},
            }
        )
        self.slot = slot

    @property
    def name(self):
        return self.slot

    async def aafter_model(self, state, runtime):
        fence = current_run_fence()
        ai, answered = _last_step(state["messages"])
        done = {m.tool_call_id for m in answered}
        checked = {}
        if ai and fence and enforced(fence):
            for call in ai.tool_calls:
                if call["name"] not in plans.MANAGED or call["id"] in done:
                    continue
                ref = state.get("skill_plans", {}).get(call["id"])
                if not ref:
                    raise ToolRecoveryBlocked("skill_plan_missing")
                async with open_run_session(fence) as db:
                    actor, _, _ = await plans.authorize(db, fence, "resume")
                    plan = await plans.load(db, fence, actor, call["id"])
                    if not plan or ref != [str(plan.plan_id), plan.plan_digest]:
                        raise ToolRecoveryBlocked("skill_plan_changed")
                    plans.verify(plan, call["args"], call["name"])
                    if plan.plan["quote"]:
                        from app.agent_runtime.skill_images import preview

                        plan.cost_preview = await preview(db, plan.plan["quote"], plan.expires_at)
                    checked[call["id"]] = plan
                    db.expunge(plan)
        return self.after_model(cast(PlanState, {**state, "_checked_skills": checked}), runtime)

    def _should_interrupt(self, tool_call, config, state, runtime):
        if tool_call["name"] in plans.MANAGED:
            plan = state["_checked_skills"].get(tool_call["id"])
            return bool(plan and plan.decision == "ASK")
        return super()._should_interrupt(tool_call, config, state, runtime)

    def _create_action_and_config(self, tool_call, config, state: Any, runtime):
        action, review = cast(
            tuple[dict, dict], super()._create_action_and_config(tool_call, config, state, runtime)
        )
        plan = state["_checked_skills"].get(tool_call["id"])
        if plan:
            review["skill_call_id"] = tool_call["id"]
            review["skill_plan"] = [str(plan.plan_id), plan.plan_digest]
            action["description"] = "이 요청에 한해 작업을 실행합니다."
            if plan.plan["quote"]:
                action["cost_required"] = True
                action["cost_preview"] = plan.cost_preview
        return cast(Any, (action, review))


def install(stack, tools, policy, guard, interrupt_on, permissions):
    fence = current_run_fence()
    if not fence or fence.contract_version != 1 or fence.skill_policy_mode == "legacy":
        return stack
    contributed = [t for item in stack for t in getattr(item, "tools", []) or []]
    prepare = PrepareSkills([*(tools or []), *contributed], policy, guard.rules if guard else None)
    if not prepare.bound_tools.keys() & plans.MANAGED:
        return stack
    if fence.skill_policy_mode == "compare":
        return [*stack, prepare]
    connection = next(
        (m for m in stack if isinstance(m, ConnectionGuardMiddleware) and m.policy.interactive),
        None,
    )
    if connection:
        connection.take_slot(HITL_SLOT)
        connection.skill_preflight = prepare
    rest = [
        m for m in stack if not isinstance(m, ProtectedApprovalMiddleware) and m is not connection
    ]
    approval = PlannedApproval(
        _merged(interrupt_on, permissions) or {}, APPROVAL_NAME if connection else HITL_SLOT
    )
    if not connection:
        approval.slot = APPROVAL_NAME
        return [*rest, approval, TailPrepare(prepare.bound_tools.values(), policy, prepare.rules)]
    return [*rest, approval, prepare, connection]


class TailPrepare(PrepareSkills):
    @property
    def name(self):
        return HITL_SLOT


async def link_actions(db, row, payload):
    from app.approvals.service import ApprovalStale

    configs = payload.get("review_configs", [])
    actions = payload.get("action_requests", [])
    linked = set()
    for index, action in enumerate(actions):
        config = configs[index] if isinstance(configs, list) and index < len(configs) else None
        ref = config.get("skill_plan") if isinstance(config, dict) else None
        if action.get("name") not in plans.MANAGED:
            if ref:
                raise ApprovalStale("stale")
            continue
        if (
            not isinstance(config, dict)
            or not isinstance(ref, list)
            or len(ref) != 2
            or not all(isinstance(x, str) for x in ref)
            or len(actions) != len(configs)
            or len(actions) != len(row.actions)
            or config.get("action_name") != action["name"]
            or config.get("allowed_decisions") != ["approve", "reject"]
            or config.get("session_consent_eligible")
            or ref[0] in linked
        ):
            raise ApprovalStale("stale")
        linked.add(ref[0])
        try:
            key = UUID(ref[0])
        except ValueError as exc:
            raise ApprovalStale("stale") from exc
        plan = await db.get(SkillPlan, key, with_for_update=True)
        if (
            not plan
            or plan.decision != "ASK"
            or config.get("skill_call_id") != plan.call_id
            or not await db.get(SkillPlanRun, (row.run_id, plan.plan_id))
            or (
                plan.tenant_id,
                plan.org_id,
                plan.user_id,
                plan.conversation_id,
                plan.plan_digest,
                plan.state,
            )
            != (
                row.tenant_id,
                row.org_id,
                row.subject_user_id,
                row.conversation_id,
                ref[1],
                "waiting",
            )
        ):
            raise ApprovalStale("stale")
        try:
            plans.verify(plan, action["args"], action["name"])
        except (KeyError, ContractError) as exc:
            raise ApprovalStale("stale") from exc
        if bool(plan.plan["quote"]) != bool(
            action.get("cost_required") or action.get("cost_preview")
        ):
            raise ApprovalStale("stale")
        if plan.plan["quote"]:
            from app.agent_runtime.skill_images import preview

            expected = await preview(db, plan.plan["quote"], plan.expires_at)
            if (
                action.get("cost_required") is not True
                or action.get("cost_preview") != expected
                or row.actions[index].get("cost_preview") != {**expected, "action_index": index}
            ):
                raise ApprovalStale("stale")
        row.expires_at = min(utc(row.expires_at), utc(plan.expires_at))
        db.add(
            SkillAction(
                tenant_id=row.tenant_id,
                org_id=row.org_id,
                user_id=row.subject_user_id,
                conversation_id=row.conversation_id,
                plan_id=plan.plan_id,
                plan_digest=plan.plan_digest,
                approval_id=row.id,
                position=index,
            )
        )


async def decide_actions(db, row):
    from app.approvals.service import ApprovalStale

    for link in await db.scalars(
        select(SkillAction).filter_by(approval_id=row.id).order_by(SkillAction.position)
    ):
        plan = await db.get_one(
            SkillPlan, link.plan_id, with_for_update=True, populate_existing=True
        )
        if (
            len(row.decisions) != len(row.actions)
            or link.position >= len(row.decisions)
            or (row.status in ("expired", "canceled") and row.decisions[link.position] != "reject")
            or (row.status not in ("expired", "canceled") and row.decided_by != plan.user_id)
            or row.decider_user_id != plan.user_id
            or plan.decision != "ASK"
            or plan.state != "waiting"
            or plan.plan_digest != link.plan_digest
            or plans.digest(plan.plan) != link.plan_digest
            or row.decisions[link.position] not in ("approve", "reject")
        ):
            raise ApprovalStale("stale")
        if row.decisions[link.position] == "approve":
            if (
                not row.resumed_run_id
                or row.decided_by != plan.user_id
                or utc(plan.expires_at) <= datetime.now(UTC)
                or settings.skill_policy_mode != "enforce"
                or plan.plan["policy"][2] != await plans.policy_key(db, plan.tenant_id)
                or (plan.plan["quote"] and not settings.skill_image_consent)
            ):
                raise ApprovalStale("stale")
            if plan.plan["quote"]:
                from app.agent_runtime.skill_images import preview

                expected = await preview(db, plan.plan["quote"], plan.expires_at)
                shown = row.actions[link.position]
                if shown.get("cost_required") is not True or shown.get("cost_preview") != {
                    **expected,
                    "action_index": link.position,
                }:
                    raise ApprovalStale("stale")
            plan.state = "approved"
            db.add(
                SkillPlanRun(
                    tenant_id=plan.tenant_id,
                    org_id=plan.org_id,
                    user_id=plan.user_id,
                    conversation_id=plan.conversation_id,
                    run_id=row.resumed_run_id,
                    plan_id=plan.plan_id,
                    call_id=plan.call_id,
                )
            )
        else:
            plan.state = row.status if row.status in ("expired", "canceled") else "rejected"
        if plan.plan["quote"]:
            from app.agent_runtime.skill_images import consent

            await consent(db, plan)
