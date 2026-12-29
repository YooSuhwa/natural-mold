from uuid import UUID

from sqlalchemy import ColumnElement, and_

from app.authz.org_context import OrgContext
from app.models.audit_event import AuditEvent
from app.models.conversation_run_input import ConversationRunInput
from app.models.gate_feedback import GateFeedback


def own_input(context: OrgContext, conversation_id: UUID) -> ColumnElement[bool]:
    return and_(
        own_event(context),
        AuditEvent.actor_type == "user",
        AuditEvent.owner_user_id == context.user_id,
        AuditEvent.target_owner_user_id == context.user_id,
        AuditEvent.target_type == "conversation",
        AuditEvent.target_id == str(conversation_id),
        ConversationRunInput.conversation_id == conversation_id,
        ConversationRunInput.user_id == context.user_id,
        ConversationRunInput.source == "chat",
        ConversationRunInput.sender_conversation_id.is_(None),
    )


def own_event(context: OrgContext) -> ColumnElement[bool]:
    return and_(
        AuditEvent.tenant_id == context.tenant_id,
        AuditEvent.org_id == context.org_id,
        AuditEvent.actor_user_id == context.user_id,
    )


def own_feedback(context: OrgContext) -> ColumnElement[bool]:
    return and_(
        GateFeedback.tenant_id == context.tenant_id,
        GateFeedback.user_id == context.user_id,
    )


def feedback_on_own_input(tenant_id: UUID) -> ColumnElement[bool]:
    return and_(
        GateFeedback.tenant_id == tenant_id,
        AuditEvent.tenant_id == tenant_id,
        AuditEvent.actor_type == "user",
        AuditEvent.actor_user_id == GateFeedback.user_id,
        AuditEvent.owner_user_id == GateFeedback.user_id,
        AuditEvent.target_owner_user_id == GateFeedback.user_id,
        AuditEvent.target_type == "conversation",
    )
