"""Spend hook — enqueues a :class:`SpendEntry` after every successful
``agent_invoke`` call so the daily aggregate tables stay current.

The hook only fires when:

* ``ctx.kind == "agent_invoke"`` (we don't roll up tool-call costs or MCP
  probes — those don't contribute to LLM spend).
* The call has at least one of ``tokens_in`` / ``tokens_out`` / ``cost_usd``
  on the :class:`HookResult` (otherwise we'd insert blank rows).

Failure isolation is provided by :class:`HookRegistry` (it logs and
continues), but we add a defensive ``try/except`` here too because dropping a
spend record must never fail an agent run.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from decimal import Decimal

from app.hooks.base import CustomHook, HookContext, HookResult, ModelCharge
from app.services.spend_writer import SpendEntry, spend_queue

logger = logging.getLogger(__name__)


class SpendHook(CustomHook):
    name = "spend_hook"
    enabled = True

    async def async_failure_hook(self, ctx: HookContext, error: Exception) -> None:
        """A later tool or model failure cannot undo earlier completed calls."""
        if ctx.completed_charges:
            await self.async_post_call_hook(ctx, HookResult(0, model_charges=ctx.completed_charges))

    async def async_post_call_hook(self, ctx: HookContext, result: HookResult) -> None:
        if ctx.kind != "agent_invoke":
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
            if not (call.tokens_in or call.tokens_out or call.cost_usd):
                continue
            try:
                await spend_queue.add(
                    SpendEntry(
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
                )
            except Exception as exc:
                logger.error(
                    "spend staging failed event_id=%s error=%s", call.event_id, type(exc).__name__
                )


__all__ = ["SpendHook"]
