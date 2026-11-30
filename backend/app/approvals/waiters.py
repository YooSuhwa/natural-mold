"""The runs that wait on approval requests: a schedule run or an Agent API run (17.3).

``settle_best_effort`` ends them when their resumed run ends; ``abandon_best_effort`` ends
them when their requests are retired without a decision. Both never fail the caller.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable

from sqlalchemy.ext.asyncio import AsyncSession

from app.approvals import api_runs, triggers
from app.authz.org_context import OrgContext
from app.database import TenantScoped
from app.workflows import tool_waits

logger = logging.getLogger(__name__)


async def persist_completed_outputs(
    run_id: uuid.UUID, context: OrgContext, secret_values: Iterable[str], db: AsyncSession
) -> None:
    """Project the checkpoint with the executor's exact redaction values before it disappears."""
    await api_runs.settle_in_transaction(db, run_id, "completed", context, secret_values)
    await tool_waits.settle_in_transaction(db, run_id, "completed", context, secret_values)


async def settle(
    run_id: uuid.UUID, status: str, context: OrgContext, secret_values: Iterable[str] = ()
) -> None:
    """Settle outstanding waiters; a durable job may retry if storage is unavailable."""
    await triggers.settle(run_id, status, context)
    await api_runs.settle(run_id, status, context, secret_values)
    await tool_waits.settle(run_id, status, context, secret_values)


async def settle_reclaimed(run_id: uuid.UUID, status: str, context: OrgContext) -> None:
    if status == "completed":
        # API/step outputs commit with the resume. A schedule needs only the status.
        await triggers.settle(run_id, status, context)
    elif status in {"stale", "failed", "canceled"}:
        await settle(run_id, status, context)


async def settle_best_effort(
    run_id: uuid.UUID,
    status: str,
    context: OrgContext,
    secret_values: Iterable[str] = (),
    *,
    completed_outputs_committed: bool = False,
) -> None:
    try:
        if completed_outputs_committed:
            await triggers.settle(run_id, status, context)
        else:
            await settle(run_id, status, context, secret_values)
    except Exception:
        logger.exception("approval waiter settle failed run_id=%s", run_id)


async def abandon_best_effort(tenant: TenantScoped, request_ids: Iterable[uuid.UUID]) -> None:
    ids = list(request_ids)
    if not ids:
        return
    try:
        await triggers.abandon(tenant, ids)
        await api_runs.abandon(tenant, ids)
        await tool_waits.abandon(tenant, ids)
    except Exception:
        logger.exception("approval waiter abandon failed requests=%s", ids)


__all__ = ["abandon_best_effort", "settle", "settle_best_effort"]
