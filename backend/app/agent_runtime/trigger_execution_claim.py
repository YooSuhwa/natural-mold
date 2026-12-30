"""Trigger execution block 1: row lock, authorization revalidation and claim.

A refused claim outside legacy returns the recorded BLOCKED run (F-08, 11.6).
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.agent_execution_scope import AgentExecutionTarget, load_agent_tree_for_execution
from app.authz.broken_links import broken_required, use_runtime_link_view
from app.authz.execution_lock_cursor import LockClass
from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import acquire_execution_proof, lock_row
from app.authz.runtime_access_planner import RuntimeAccessPlan
from app.authz.trigger_scope import personal_trigger_predicate, require_trigger_actor
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import admit_input
from app.conversation_gate.policy import GateScope, current_web_ingress_policy
from app.exceptions import AppError
from app.guardrails.conversation_copies import REFUSED_INPUT_PREVIEW
from app.models.agent import Agent
from app.models.agent_trigger import AgentTrigger
from app.models.agent_trigger_run import AgentTriggerRun
from app.services import chat_service, trigger_service

logger = logging.getLogger("app.agent_runtime.trigger_executor")


@dataclass(slots=True)
class TriggerClaim:
    trigger: AgentTrigger
    context: OrgContext
    agent: Agent
    blocked_tools: list[Any]
    tools_config: list[dict[str, Any]]
    run: AgentTriggerRun
    blocked_links: list[dict[str, object]] = field(default_factory=list)
    agent_skills: list[dict[str, Any]] | None = None
    access_plan: RuntimeAccessPlan | None = None


async def claim_trigger_run(
    db: AsyncSession,
    trigger_id: str,
    trigger_uuid: uuid.UUID,
    *,
    force: bool,
    firing_id: uuid.UUID | None = None,
) -> TriggerClaim | AgentTriggerRun | None:
    trigger = await db.scalar(select(AgentTrigger).where(AgentTrigger.id == trigger_uuid))
    if not trigger:
        logger.info("Trigger %s skipped (not found)", trigger_id)
        return None

    try:
        context = await require_trigger_actor(db, trigger)
        proof = await acquire_execution_proof(db, context, root_agent_id=trigger.agent_id)
        target = AgentExecutionTarget(trigger.agent_id, context, run=True)
        await load_agent_tree_for_execution(db, target)
        trigger = await lock_row(
            db,
            proof.cursor,
            LockClass.TRIGGER,
            trigger_uuid,
            select(AgentTrigger)
            .where(
                personal_trigger_predicate(context),
                AgentTrigger.id == trigger_uuid,
                AgentTrigger.agent_id == trigger.agent_id,
            )
            .with_for_update()
            .execution_options(populate_existing=True),
        )
        if trigger is None:
            return None
        briefing = "moldy_calendar_v1" in trigger.schedule_config
        if firing_id is not None and not briefing:
            accepted = await db.get(AgentTriggerRun, firing_id, populate_existing=True)
            if accepted is not None:
                return accepted if accepted.trigger_id == trigger_uuid else None
        use_runtime_link_view(db)
        agent = await chat_service.get_agent_with_tools(db, trigger.agent_id, context)
        if agent is None:
            return None
        if agent.is_moldy_managed is True or briefing:
            from app.agent_runtime.trigger_calendar import job_clock

            if agent.is_moldy_managed is not True:
                return None
            return await trigger_service.fire_briefing(
                db,
                context,
                trigger,
                job_clock().get("calendar", {}),
                force=force,
                firing_id=firing_id,
            )
        blocked_links = await broken_required(db, agent.id)
        runtime = await chat_service.prepare_authorized_runtime(
            agent, path="trigger", context=context, db=db, identity=None
        )
        blocked_tools = await chat_service.trigger_blocked_tools_for_agent_tree(
            agent, context=context, db=db, plan=runtime.plan
        )
    except AppError as exc:
        logger.info("Trigger %s skipped (authorization: %s)", trigger_id, exc.code)
        return await trigger_service.record_blocked_claim(
            db, trigger_uuid, exc, force=force, firing_id=firing_id
        )

    in_flight = await trigger_service.find_in_flight_run(db, trigger_uuid)
    if in_flight is not None:
        logger.info("Trigger %s skipped (run %s already in flight)", trigger_id, in_flight.id)
        if force:
            raise trigger_service.TriggerRunInFlightError(in_flight.id)
        return None

    source = "run_now" if force else "scheduled"
    asked = {"message": trigger.input_message}
    if trigger.stop_condition:
        asked["stop_condition"] = trigger.stop_condition
    try:
        policy = await current_web_ingress_policy(db, context.tenant_id)
        checked, proof = await admit_input(
            policy,
            GateScope.from_context(context, trigger.id, "input", "trigger", sender="system"),
            asked,
        )
    except GateRejected as exc:
        code = "guardrail_blocked" if exc.reason == GateReason.POLICY_BLOCKED else exc.code
        failed = await trigger_service.start_trigger_run(
            db, trigger, source=source, firing_id=firing_id, admitted_message=REFUSED_INPUT_PREVIEW
        )
        await trigger_service.finish_trigger_run(
            db,
            trigger=trigger,
            run=failed,
            conversation=None,
            status="failed",
            reason_code=code,
            error_message=code,
            refused=True,
        )
        await db.refresh(failed)
        return failed
    run = await trigger_service.start_trigger_run(
        db,
        trigger,
        source=source,
        firing_id=firing_id,
        admitted_message=checked["message"],
        admitted_condition=checked.get("stop_condition"),
    )
    from app.conversation_gate.observations import record_input

    await record_input(db, proof, target_type="agent_trigger")
    tools = runtime.tools_config
    return TriggerClaim(
        trigger,
        context,
        agent,
        blocked_tools,
        tools,
        run,
        blocked_links,
        agent_skills=runtime.agent_skills,
        access_plan=runtime.plan,
    )
