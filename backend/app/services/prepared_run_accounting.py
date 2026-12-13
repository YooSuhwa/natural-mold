"""Spend/audit booking for prepared runs, outside the graph (parent Task 10, I16/I19).

Prepared dispatch runs the frozen graph with the DB-writing hook framework
disabled (those writes are outside the I14 run write capability). Once the
lease has terminalized, the worker books the same ``agent_invoke`` lifecycle
the legacy stream body would have (``SpendHook`` spend entry, ``AuditHook``
credential audit row, any custom hook) by reusing the registered hooks with
the legacy ``HookContext``/``HookResult`` construction.

Capability scope: the hook context is built only from the resolver's
secret-free metadata config and must name the lease's exact user and agent;
anything else books nothing. Booking never fails the run.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Iterator, Sequence
from contextlib import ExitStack, asynccontextmanager, contextmanager
from typing import Any

from app.agent_runtime.agent_stream_hooks import _hook_ctx_for_agent, _hook_result_from_usage
from app.agent_runtime.runtime_config import AgentConfig, PreparedRunBinding
from app.agent_runtime.runtime_hydration_guard import active_lease_run
from app.agent_runtime.spend_callback import PreparedUsage
from app.agent_runtime.streaming import StreamErrorRecord
from app.hooks.base import ModelCharge
from app.hooks.builtin import spend_hook
from app.observability.conversation_privacy import private_chat_diagnostics

logger = logging.getLogger(__name__)


def _matches(cfg: AgentConfig, binding: PreparedRunBinding) -> bool:
    context = cfg.org_context
    return (context.user_id, context.org_id, context.tenant_id, cfg.agent_id) == (
        binding.user_id,
        binding.org_id,
        binding.tenant_id,
        str(binding.agent_id),
    )


@contextmanager
def prepared_measurements(cfg: AgentConfig, binding: PreparedRunBinding) -> Iterator[PreparedUsage]:
    """Keep exact-run measurements locked until the lease and its booking have exited."""
    ctx = _hook_ctx_for_agent(cfg)
    with ExitStack() as owner:

        async def preserve(call: ModelCharge) -> None:
            if (
                ctx is not None
                and ctx.user_id == binding.user_id
                and _matches(cfg, binding)
                and active_lease_run() == str(binding.run_id)
                and (call.tokens_in or call.tokens_out or call.cost_usd)
            ):
                await spend_hook.spend_queue.retain(spend_hook.spend_entry(ctx, call), owner)

        yield PreparedUsage(preserve)


@asynccontextmanager
async def prepared_spend(
    cfg: AgentConfig, binding: PreparedRunBinding
) -> AsyncIterator[dict[str, Any]]:
    """Invoke and API streams lack a chat owner. Write only after leaving the lease."""
    from app.hooks import SpendHook

    with prepared_measurements(cfg, binding) as usage:
        try:
            yield usage
        finally:
            if usage and _matches(cfg, binding):
                ctx = _hook_ctx_for_agent(cfg)
                if ctx is not None:
                    await SpendHook().async_post_call_hook(ctx, _hook_result_from_usage(0, usage))


async def book_prepared_usage(
    cfg: AgentConfig,
    binding: PreparedRunBinding,
    *,
    usage: dict[str, Any],
    started: float,
    error: BaseException | None,
    stream_errors: Sequence[StreamErrorRecord],
    hook_metadata_extra: dict[str, Any] | None = None,
) -> bool:
    """Run the legacy post/failure hook lifecycle once; ``True`` when booked."""

    from app.hooks import hooks

    ctx = _hook_ctx_for_agent(cfg)
    if ctx is None or ctx.user_id != binding.user_id or not _matches(cfg, binding):
        return False
    if hook_metadata_extra:
        ctx.metadata.update(hook_metadata_extra)
    result = _hook_result_from_usage(int((time.monotonic() - started) * 1000), usage)
    ctx.completed_charges = result.model_charges
    try:
        if isinstance(error, asyncio.CancelledError):
            if not usage:
                return False
            await hooks.run_post(ctx, result)
        elif isinstance(error, Exception):
            await hooks.run_failure(ctx, error)
        elif error is not None:
            return False
        elif stream_errors:
            await hooks.run_failure(ctx, stream_errors[0].error)
        else:
            await hooks.run_post(ctx, result)
    except Exception:
        logger.warning(
            "prepared run usage booking failed run_id=%s",
            binding.run_id,
            exc_info=not private_chat_diagnostics(),
        )
        return False
    return True
