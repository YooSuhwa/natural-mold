"""Delivery keeps a completed job's live authority locked through notification commit."""

from uuid import uuid4

import pytest
from sqlalchemy import delete, select
from sqlalchemy.exc import DBAPIError

from app.config import settings
from app.models.agent_subagent import AgentSubAgentLink
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.schemas.independent_chat_job import IndependentJobCreate
from app.services.conversation_run_state import transition_run
from app.services.independent_jobs import accept_independent_job
from app.services.independent_notification_delivery import lock_job_delivery
from tests.feature_setting_helpers import company_allows_independent_work
from tests.integration.test_conversation_queue_concurrency import _postgres_session_factory
from tests.integration.test_independent_chat_job_idempotency import _accepted_parent


async def test_delivery_locks_live_delegation_until_bell_commit(monkeypatch):
    sessions, engine = _postgres_session_factory()
    company_allows_independent_work(monkeypatch)
    monkeypatch.setattr(settings, "independent_chat_jobs_enabled", True)
    try:
        ctx, cid, rid, child = await _accepted_parent(sessions)
        async with sessions() as db:
            parent = await db.get_one(Conversation, cid)
            accepted = await accept_independent_job(
                db,
                parent,
                rid,
                IndependentJobCreate(
                    request_id=uuid4(), target_id=child, instruction="Read the source."
                ),
                ctx,
            )
            job = accepted.job
            run = await db.get_one(ConversationRun, job.child_run_id)
            await transition_run(db, run, "running", worker_instance_id="moldy-eg-e-notice")
            await transition_run(db, run, "completed")
            await db.commit()

        async def delivery(db):
            return await lock_job_delivery(
                db, ctx, job_id=job.id, conversation_id=job.child_conversation_id, run_id=run.id
            )

        link = AgentSubAgentLink.sub_agent_id == child
        async with sessions() as sender, sessions() as editor:
            assert await delivery(sender)
            with pytest.raises(DBAPIError) as locked:
                await editor.scalar(
                    select(AgentSubAgentLink.parent_agent_id)
                    .where(link)
                    .with_for_update(nowait=True)
                )
            assert getattr(locked.value.orig, "sqlstate", None) == "55P03"
            await editor.rollback()
            await sender.commit()
            await editor.execute(delete(AgentSubAgentLink).where(link))
            await editor.commit()
            assert not await delivery(sender)
    finally:
        await engine.dispose()
