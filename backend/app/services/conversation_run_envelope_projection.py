"""Compatibility projections from durable ConversationRun state."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import load_only, noload

from app.conversation_runs.site import API_JOB
from app.jobs import wake
from app.models.agent_api import AgentApiRun
from app.models.agent_trigger_run import AgentTriggerRun
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.job import Job
from app.models.workflow import WorkflowStepRun


@dataclass(frozen=True, slots=True)
class UnlinkedEnvelopeConflicts:
    api_run_ids: tuple[uuid.UUID, ...]
    trigger_run_ids: tuple[uuid.UUID, ...]

    @property
    def exists(self) -> bool:
        return bool(self.api_run_ids or self.trigger_run_ids)


def api_status_for_run(status: str) -> str:
    return {
        "queued": "pending",
        "running": "running",
        "canceling": "canceling",
        "completed": "succeeded",
        "canceled": "canceled",
        # 17.3: paused for the deployment owner's inbox; the resumed run settles it.
        "interrupted": "waiting",
    }.get(status, "failed")


def trigger_status_for_run(status: str) -> str:
    return {
        "queued": "queued",
        "running": "running",
        "canceling": "canceling",
        "completed": "success",
        "canceled": "canceled",
        # 17.3: paused for the approval inbox; the resumed run settles it.
        "interrupted": "waiting",
    }.get(status, "failed")


def workflow_step_status_for_run(status: str) -> str:
    """A step follows its run until the workflow runner records the result: a finished
    run stays ``running`` here (the runner checks and stores the output, workflow 3.5)."""
    return {
        "queued": "queued",
        "running": "running",
        "canceling": "running",
        "completed": "running",
        "canceled": "canceled",
        "interrupted": "waiting",
    }.get(status, "failed")


async def project_owned_envelopes(
    db: AsyncSession, run: ConversationRun, *, api_answer: str | None = None
) -> None:
    api_run = await db.scalar(
        select(AgentApiRun)
        .options(
            load_only(
                AgentApiRun.id,
                AgentApiRun.conversation_run_id,
                AgentApiRun.status,
                AgentApiRun.mode,
                raiseload=True,
            ),
            noload(AgentApiRun.deployment),
            noload(AgentApiRun.thread),
        )
        .where(AgentApiRun.conversation_run_id == run.id)
        .execution_options(populate_existing=True, autoflush=False)
    )
    trigger_run = await db.scalar(
        select(AgentTriggerRun)
        .options(
            load_only(
                AgentTriggerRun.id,
                AgentTriggerRun.conversation_run_id,
                AgentTriggerRun.status,
                raiseload=True,
            ),
            noload(AgentTriggerRun.trigger),
            noload(AgentTriggerRun.conversation),
        )
        .where(AgentTriggerRun.conversation_run_id == run.id)
        .execution_options(populate_existing=True, autoflush=False)
    )
    step = await db.scalar(
        select(WorkflowStepRun)
        .options(
            load_only(
                WorkflowStepRun.id,
                WorkflowStepRun.conversation_run_id,
                WorkflowStepRun.status,
                raiseload=True,
            )
        )
        .where(WorkflowStepRun.conversation_run_id == run.id)
        .execution_options(populate_existing=True, autoflush=False)
    )
    if step is not None and step.status not in ("completed", "unknown"):
        step.status = workflow_step_status_for_run(run.status)
    if api_run is not None:
        api_run.status = api_status_for_run(run.status)
        if run.status == "completed" and (
            api_answer is not None or api_run.mode in {"stream", "openai_stream"}
        ):
            # A caller can observe success as soon as this transaction commits.
            api_run.output = {"answer": api_answer} if api_answer is not None else {}
            api_run.finished_at = run.completed_at
        if run.status == "canceled":
            # A canceled run needs no worker slot to report its outcome to the HTTP waiter.
            # A worker that already took the job settles its own claim.
            job_id = await db.scalar(
                update(Job)
                .where(
                    Job.type == API_JOB,
                    Job.resource_id == str(run.id),
                    Job.idempotency_key == str(api_run.id),
                    Job.state == "queued",
                )
                .values(
                    state="succeeded",
                    result={"status": "canceled"},
                    progress=100,
                    finished_at=func.now(),
                )
                .returning(Job.id)
            )
            if job_id is not None:
                await wake.announce(db, wake.job_key(job_id))
    if trigger_run is not None:
        trigger_run.status = trigger_status_for_run(run.status)


async def active_unlinked_envelopes(
    db: AsyncSession,
    agent_ids: Sequence[uuid.UUID],
) -> UnlinkedEnvelopeConflicts:
    if not agent_ids:
        return UnlinkedEnvelopeConflicts((), ())
    api_ids = tuple(
        await db.scalars(
            select(AgentApiRun.id)
            .join(Conversation, Conversation.id == AgentApiRun.conversation_id)
            .where(
                Conversation.agent_id.in_(agent_ids),
                AgentApiRun.conversation_run_id.is_(None),
                AgentApiRun.status.in_(("pending", "running", "canceling")),
            )
            .order_by(AgentApiRun.id)
        )
    )
    trigger_ids = tuple(
        await db.scalars(
            select(AgentTriggerRun.id)
            .where(
                AgentTriggerRun.agent_id.in_(agent_ids),
                AgentTriggerRun.conversation_run_id.is_(None),
                AgentTriggerRun.status.in_(("queued", "running", "canceling")),
            )
            .order_by(AgentTriggerRun.id)
        )
    )
    return UnlinkedEnvelopeConflicts(api_ids, trigger_ids)


__all__ = [
    "UnlinkedEnvelopeConflicts",
    "active_unlinked_envelopes",
    "api_status_for_run",
    "project_owned_envelopes",
    "trigger_status_for_run",
    "workflow_step_status_for_run",
]
