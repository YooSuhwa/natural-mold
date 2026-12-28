from __future__ import annotations

import asyncio
import json
from contextlib import aclosing
from dataclasses import dataclass, replace
from decimal import Decimal
from functools import partial
from time import monotonic_ns
from uuid import uuid5

from app.agent_runtime.run_secrets import get_run_secrets
from app.agent_runtime.runtime.model_response_content import hit_output_limit
from app.authz.execution_mode import bind_org
from app.config import settings
from app.execution_digest import canonical_bytes
from app.hooks.base import ModelCharge
from app.llm_gateway import transports
from app.llm_gateway.guard import GatewayGuard, usage_of
from app.models.skill import Skill
from app.models.skill_evaluation import SkillEvaluationSet
from app.services.execution_contract.evaluation import claim_evaluation
from app.services.execution_contract.settlement import Evidence, Line, reconcile
from app.services.skill_evaluation_usage import UNPRICED, LlmUsageCollector
from app.services.skill_evaluation_worker_types import SkillEvaluationExecutionError
from app.skills.package_hash import compute_package_tree_hash

from . import evaluation_gateway, evaluation_send, paid
from .evaluation_routes import resolve_answer_key
from .evaluation_secrets import contains_credential
from .evidence import held, now


@dataclass(frozen=True, slots=True)
class PaidAnswer:
    text: str
    finished: bool


def _final_answer(response) -> PaidAnswer:
    text = evaluation_gateway.answer_text(response.content)
    if text is None:
        raise held()
    if isinstance(response, evaluation_gateway.Receipt):
        return PaidAnswer(text, True)
    metadata = getattr(response, "response_metadata", None) or {}
    additional = getattr(response, "additional_kwargs", None) or {}
    if (
        not isinstance(metadata, dict)
        or not isinstance(additional, dict)
        or not evaluation_gateway.is_final_message(metadata, direct_sdk=True)
        or not evaluation_gateway.is_final_message(additional)
        or getattr(response, "tool_calls", None)
        or getattr(response, "invalid_tool_calls", None)
        or hit_output_limit(response)
    ):
        raise held()
    finished = any(metadata.get(k) for k in ("finish_reason", "stop_reason", "status"))
    return PaidAnswer(text, finished)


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
        return (await self.request_answer(slot, system, payload)).text

    async def request_answer(self, slot, system, payload) -> PaidAnswer:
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
        await paid.verify_quote(db, ctx, skill, cases, plan)
        if compute_package_tree_hash(self.mounted) != plan["skill"]["installation"][2]:
            raise held()
        path = plan.get("send_path")
        key = None
        if path == "llm_gateway":
            key = await resolve_answer_key(db, ctx, plan["options"]["grader_model_id"])
        messages = [("system", system), ("human", body)]
        ask = None
        if not evaluation_send.through_agentgateway(path, plan["provider"], plan.get("gateway")):
            ask = partial((await paid.provider(db, plan)).ainvoke, messages)
        if contains_credential(canonical_bytes([system, body]), get_run_secrets()):
            raise held()
        self.price = await paid.verify_quote(db, ctx, skill, cases, plan)
        intent, quote = paid.allocation(context, slot)
        grant = await claim_evaluation(db, ctx, context.run_id, intent, quote)
        await db.commit()
        if not grant.send:
            raise SkillEvaluationExecutionError("already_sent")

        async def guarded(guard: GatewayGuard):
            if ask:
                return await guard.send(ask, measure=usage_of)
            opened = transports.chat_model(guard, max_tokens=paid.OUTPUT_LIMIT, temperature=0)
            async with aclosing(opened) as owned:
                return await owned.model.ainvoke(messages)

        stamp = now()
        started = monotonic_ns()
        try:
            response = await evaluation_send.dispatch(
                db,
                context,
                slot,
                grant,
                seconds=plan.get("call_timeout", settings.skill_evaluation_case_timeout_seconds),
                legacy=ask,
                call=guarded,
                key=key,
            )
            duration_ms = (monotonic_ns() - started) / 1_000_000
            if bool(plan.get("gateway")) != isinstance(response, evaluation_gateway.Receipt):
                raise held()
        except (Exception, asyncio.CancelledError) as error:
            evidence = Evidence("unknown", slot)
            if isinstance(error, evaluation_send.NotSent):
                evidence = evaluation_send.unsent(slot, error.reason)
            await bind_org(db, ctx.tenant_id, ctx.org_id)
            await reconcile(db, grant.attempt_id, evidence)
            await db.commit()
            raise
        receipt = response if isinstance(response, evaluation_gateway.Receipt) else None
        billed = receipt.charged if receipt else None
        before = len(usage.measurements)
        incoming, outgoing = usage.add_response(response, pricing=self.price, billed_usd=billed)
        amount = None
        cached = None
        if len(usage.measurements) > before:
            if receipt:
                amount = billed
            elif self.price.cost_per_cache_read_token is not None:
                details = response.usage_metadata.get("input_token_details")
                if isinstance(details, dict) and not details.get("cache_creation"):
                    cached = details.get("cache_read")
                    amount = self.price.cost_for(incoming, outgoing, tokens_cached=cached)
                    if amount is not None:
                        usage.billed_costs[before] = amount
            else:
                amount = self.price.cost_for(incoming, outgoing)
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
            elif cached is not None:
                line = replace(line, amount=amount, tokens_cached=cached)
            settled = await reconcile(
                db, grant.attempt_id, Evidence("charged", line.source or slot), (line,)
            )
            if settled.effect_state == "conflict":
                amount = None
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
        return _final_answer(response)
