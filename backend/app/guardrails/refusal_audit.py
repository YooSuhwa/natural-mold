"""Record a company-authorized resend before the second model receives the request."""

from __future__ import annotations

from sqlalchemy import select

from app.authz.org_context import OrgContext
from app.database import tenant_session
from app.guardrails.events import parse_uuid
from app.models.conversation_run import ConversationRun
from app.services import audit_service


async def record_refusal_resend(
    context: OrgContext,
    thread_id: str,
    run_id: str | None,
    source: str | None,
    destination: str,
) -> None:
    async with tenant_session(context) as db:
        conversation_id = parse_uuid(thread_id)
        ident = parse_uuid(run_id)
        if conversation_id and ident:
            run = await db.scalar(
                select(ConversationRun)
                .where(
                    ConversationRun.id == ident,
                    ConversationRun.conversation_id == conversation_id,
                    ConversationRun.tenant_id == context.tenant_id,
                    ConversationRun.org_id == context.org_id,
                    ConversationRun.user_id == context.user_id,
                )
                .with_for_update()
            )
            if run is not None:
                run.metadata_json = {**(run.metadata_json or {}), "refusal_retried": True}
        await audit_service.record_event(
            db,
            actor_type="system",
            action="model.refusal_retry",
            target_type="conversation",
            target_id=conversation_id,
            outcome="success",
            run_id=run_id,
            tenant_id=context.tenant_id,
            org_id=context.org_id,
            owner_user_id=context.user_id,
            metadata={"source_provider": source, "destination_provider": destination},
        )
        await db.commit()
