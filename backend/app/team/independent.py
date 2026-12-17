"""Bind a registered background delegation to its parent without borrowing its run."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_mode import enroll_new_chat
from app.authz.org_context import OrgContext
from app.authz.organization_execution_proof import live_proof
from app.config import settings
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.independent_chat_job import IndependentChatJob
from app.services.execution_contract.admission import accept, bind_participant, request_for_run
from app.services.execution_contract.identity import Origin, Scope, fingerprints
from app.team.access import deny
from app.team.settings import read_policy


async def register_job(
    db: AsyncSession,
    ctx: OrgContext,
    parent: ConversationRun,
    job: IndependentChatJob,
    child: ConversationRun,
    item: ConversationRunInput,
) -> None:
    if (
        not settings.team_messaging_enabled
        or not settings.inbox_agent_sources_enabled
        or job.origin != "agent"
        or parent.execution_contract_version != 1
        or not await enroll_new_chat(db, ctx)
    ):
        return
    root = await read_policy(db, ctx, job.parent_agent_id)
    target = await read_policy(db, ctx, job.child_agent_id)
    if not (root.effective.team_parent and target.effective.team_parent):
        return
    proof = live_proof(db)
    request = await request_for_run(db, parent.id)
    if (
        not proof
        or not request
        or not proof.covers_conversation(parent.conversation_id)
        or not proof.covers_conversation(child.conversation_id)
        or request.conversation_id != parent.conversation_id
        or request.caller_user_id != ctx.user_id
        or request.state != "running"
        or parent.cancel_requested_at
        or parent.status != "running"
        or parent.agent_id != job.parent_agent_id
        or job.parent_run_id != parent.id
        or job.child_run_id != child.id
        or child.agent_id != job.child_agent_id
        or child.conversation_id != job.child_conversation_id
        or item.run_id != child.id
        or item.sender_task_id != job.id
        or item.sender_run_id != parent.id
        or item.sender_conversation_id != parent.conversation_id
        or not job.tool_call_id
    ):
        raise deny()
    result = await accept(
        db,
        Origin(
            Scope(ctx.tenant_id, ctx.org_id),
            "start",
            ctx.user_id,
            child.conversation_id,
            str(job.id),
            origin_request_id=request.request_id,
        ),
        proof,
        fingerprints([job.request_digest, job.tool_call_id, str(parent.id), str(item.id)]),
        config_digest=job.capability_sha256,
        input_id=item.id,
        deadline=request.deadline,
    )
    if not result.created:
        raise deny()
    person = await bind_participant(db, result.request_id, child)
    if person.actor_agent_id != job.child_agent_id:
        raise deny()
    item.execution_request_id = result.request_id
    await db.flush()
