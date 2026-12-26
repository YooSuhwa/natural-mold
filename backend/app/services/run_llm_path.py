"""Note on each run which way its model calls left, and why it did not take a lease."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Literal
from uuid import UUID

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.conversation_run import ConversationRun

logger = logging.getLogger(__name__)


async def record_llm_path(
    sessions: Callable[[], AsyncSession],
    run_id: UUID,
    path: Literal["lease", "ordinary"],
    reason: str | None = None,
) -> None:
    """A missing note must not stop an answer."""
    try:
        async with sessions() as db:
            await db.execute(
                update(ConversationRun)
                .where(ConversationRun.id == run_id)
                .values(
                    llm_path=path,
                    llm_fallback_reason=reason[:160] if reason else None,
                    updated_at=ConversationRun.updated_at,
                )
                .execution_options(synchronize_session=False)
            )
            await db.commit()
    except Exception:
        logger.warning("llm path was not recorded run_id=%s", run_id, exc_info=True)
