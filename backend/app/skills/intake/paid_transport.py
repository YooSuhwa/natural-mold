from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from decimal import Decimal
from time import monotonic_ns
from uuid import uuid5

from app.agent_runtime.runtime.model_response_content import hit_output_limit
from app.authz.execution_mode import bind_org
from app.config import settings
from app.hooks.base import ModelCharge
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationSet
from app.services.execution_contract.evaluation import claim_evaluation
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.skill_evaluation_usage import UNPRICED, LlmUsageCollector
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills.package_hash import compute_package_tree_hash

from . import evaluation_gateway, evaluation_send, paid
from .evidence import held, now


class PaidCaller:
    def __init__(self, db, context, mounted):
        self.db = db
        self.context = context
        self.mounted = mounted
        self.usage = LlmUsageCollector()
        self.events = []
        self.price = UNPRICED
        self._lock = asyncio.Lock()

    async def request(self, slot, system, payload):
        async with self._lock:
            return await self._send(slot, system, payload)

    async def _send(self, slot, system, payload):
        db, context = self.db, self.context
        ctx, plan = context.organization, context.config["quote"]
        usage = self.usage
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False)
        if (
            len((system + body).encode()) + 256 > paid.INPUT_LIMIT
            or usage.model_calls >= plan["maximum"]
        ):
            raise held()
        await db.commit()
        await bind_org(db, ctx.tenant_id, ctx.org_id)
        skill = await db.get(Skill, context.skill_id, populate_existing=True)
        cases = await db.get(SkillEvaluationSet, context.evaluation_set_id, populate_existing=True)
        self.price = await paid.verify_quote(db, ctx, skill, cases, plan)
        if compute_package_tree_hash(self.mounted) != plan["skill"]["installation"][2]:
            raise held()
        model = await paid.provider(db, plan)
        intent, quote = paid.allocation(context, slot)
        grant = await claim_evaluation(db, ctx, context.run_id, intent, quote)
        await db.commit()
        if not grant.send:
            raise SkillEvaluationExecutionError("already_sent")
        messages = [("system", system), ("human", body)]
        stamp = now()
        started = monotonic_ns()
        try:
            response = await asyncio.wait_for(
                evaluation_send.dispatch(
                    db,
                    context,
                    slot,
                    grant,
                    legacy=lambda: model.ainvoke(messages),
                    payload=messages,
                ),
                plan.get("call_timeout", settings.skill_evaluation_case_timeout_seconds),
            )
            duration_ms = (monotonic_ns() - started) / 1_000_000
            if plan.get("gateway") and not isinstance(response, evaluation_gateway.Receipt):
                raise held()
        except (Exception, asyncio.CancelledError):
            await bind_org(db, ctx.tenant_id, ctx.org_id)
            await reconcile(db, grant.attempt_id, Evidence("unknown", slot))
            await db.commit()
            raise
        receipt = response if isinstance(response, evaluation_gateway.Receipt) else None
        billed = receipt.charged if receipt else None
        before = len(usage.measurements)
        incoming, outgoing = usage.add_response(response, pricing=self.price, billed_usd=billed)
        amount = None
        if len(usage.measurements) > before:
            amount = billed if billed is not None else self.price.cost_for(incoming, outgoing)
        await bind_org(db, ctx.tenant_id, ctx.org_id)
        event_id = uuid5(grant.attempt_id, "model")
        if amount is None:
            await reconcile(db, grant.attempt_id, Evidence("unknown", slot))
        else:
            line = Line.measured(
                ModelCharge(event_id, incoming, outgoing, float(amount), None, stamp.date())
            )
            if receipt:
                line = replace(line, amount=amount, source=receipt.reference(plan["gateway"]))
            await reconcile(db, grant.attempt_id, Evidence("charged", line.source or slot), (line,))
        await db.commit()
        await asyncio.sleep(0)
        event = {
            "slot": slot,
            "at": stamp.isoformat(),
            "event_id": str(event_id),
            "attempt_id": str(grant.attempt_id),
        }
        if slot.startswith("answer/"):
            event.update(duration_ms=duration_ms, tokens_in=incoming, tokens_out=outgoing)
        self.events.append(event)
        if (
            amount is None
            or amount > Decimal(plan["unit"])
            or incoming > paid.INPUT_LIMIT
            or outgoing > paid.OUTPUT_LIMIT
        ):
            raise held()
        text = evaluation_gateway.answer_text(response.content)
        if text is None or hit_output_limit(response):
            raise held()
        return text
