"""Book completed calls that did not go through the gateway ledger.

For these calls, the ordinary runner gets a per-call writer. Prepared leases
defer booking until their owner exits. Gateway calls have a separate settlement
even if cancellation leaves only a partial summary here.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from app.hooks.base import CustomHook, HookContext, HookResult, ModelCharge
from app.services.spend_writer import SpendEntry, spend_queue

logger = logging.getLogger(__name__)


def spend_entry(ctx: HookContext, call: ModelCharge) -> SpendEntry:
    return SpendEntry(
        event_id=call.event_id,
        date=call.usage_date or datetime.now(UTC).date(),
        user_id=ctx.billing_user_id or ctx.user_id,
        org_id=ctx.org_id,
        tenant_id=ctx.tenant_id,
        agent_id=ctx.agent_id,
        model_id=call.model_id or ctx.model_id,
        tokens_in=call.tokens_in,
        tokens_out=call.tokens_out,
        cost_usd=Decimal(str(call.cost_usd or 0)),
    )


class SpendHook(CustomHook):
    name = "spend_hook"
    enabled = True

    async def async_pre_call_hook(self, ctx: HookContext) -> None:
        if ctx.kind != "agent_invoke":
            return

        async def record(charge: ModelCharge) -> None:
            await self.async_post_call_hook(ctx, HookResult(0, model_charges=(charge,)))

        ctx.record_charge = record

    async def async_failure_hook(self, ctx: HookContext, error: Exception) -> None:
        """A later tool or model failure cannot undo earlier completed calls."""
        if ctx.completed_charges:
            await self.async_post_call_hook(ctx, HookResult(0, model_charges=ctx.completed_charges))

    async def async_post_call_hook(self, ctx: HookContext, result: HookResult) -> None:
        if ctx.kind != "agent_invoke":
            return
        if result.gateway_handled and not result.model_charges:
            return
        calls = result.model_charges or (
            ModelCharge(
                uuid.uuid5(uuid.NAMESPACE_URL, f"moldy/spend/{ctx.request_id}"),
                result.tokens_in or 0,
                result.tokens_out or 0,
                result.cost_usd,
            ),
        )
        for call in calls:
            if call.gateway_booked or call.event_id in ctx.accepted_charges:
                continue
            if not (call.tokens_in or call.tokens_out or call.cost_usd):
                continue
            try:
                await spend_queue.add(spend_entry(ctx, call))
                ctx.accepted_charges.add(call.event_id)
            except Exception as exc:
                logger.error(
                    "spend staging failed event_id=%s error=%s", call.event_id, type(exc).__name__
                )


__all__ = ["SpendHook"]
