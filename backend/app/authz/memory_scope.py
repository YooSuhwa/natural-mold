"""Memory roots authorize every surviving private parent before hydration or mutation.

``shared`` (F-09, 11.8) names agents the caller may run but does not own: the caller's
own records/proposals and conversations on them are admitted too. Empty (the default,
and always outside enforce) keeps the owner-only SQL unchanged.
"""

from collections.abc import Collection
from typing import Any
from uuid import UUID

from sqlalchemy import Select, and_, or_, select
from sqlalchemy.sql.elements import ColumnElement

from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.models.agent import Agent
from app.models.conversation import ROOM_SOURCE, Conversation
from app.models.memory import (
    MEMORY_APPROVAL_CHANNELS,
    MemoryProposal,
    MemoryRecord,
    UserMemorySettings,
)


def disabled_memory_owners() -> Select[tuple[UUID]]:
    return select(UserMemorySettings.user_id).where(
        or_(
            UserMemorySettings.memory_enabled.is_(False),
            UserMemorySettings.memory_read_enabled.is_(False),
            UserMemorySettings.approval_mode == "off",
        )
    )


def _agent_parent(
    column: Any, parent: type, context: OrgContext, shared: Collection[UUID]
) -> ColumnElement[bool]:
    owned = (
        select(Agent.id)
        .where(Agent.id == column, private_scope_predicate(Agent, context))
        .correlate(parent)
        .exists()
    )
    terms = [column.is_(None), owned]
    if shared:
        terms.append(column.in_(sorted(shared)))
    return or_(*terms)


def private_memory_source_conversation_predicate(
    context: OrgContext, shared: Collection[UUID] = ()
) -> ColumnElement[bool]:
    return and_(
        private_scope_predicate(Conversation, context),
        Conversation.source != ROOM_SOURCE,
        _agent_parent(Conversation.agent_id, Conversation, context, shared),
    )


def _source_conversation(
    column: Any, parent: type, context: OrgContext, shared: Collection[UUID]
) -> ColumnElement[bool]:
    return or_(
        column.is_(None),
        select(Conversation.id)
        .where(
            Conversation.id == column,
            private_memory_source_conversation_predicate(context, shared),
        )
        .correlate(parent)
        .exists(),
    )


def private_memory_record_predicate(
    context: OrgContext, shared: Collection[UUID] = ()
) -> ColumnElement[bool]:
    return and_(
        private_scope_predicate(MemoryRecord, context),
        _agent_parent(MemoryRecord.agent_id, MemoryRecord, context, shared),
        _source_conversation(MemoryRecord.source_conversation_id, MemoryRecord, context, shared),
    )


def recallable_memory_record_predicate(
    context: OrgContext, shared: Collection[UUID] = ()
) -> ColumnElement[bool]:
    """Owner, surviving parents, and approval attestation for search and indexing."""
    return and_(
        private_memory_record_predicate(context, shared),
        MemoryRecord.flags["legacy_rejected"].as_string().is_(None),
        MemoryRecord.deleted_at.is_(None),
        MemoryRecord.revoked_at.is_(None),
        MemoryRecord.revoked_by.is_(None),
        or_(
            and_(
                MemoryRecord.approved_by == context.user_id,
                MemoryRecord.approved_at.is_not(None),
                MemoryRecord.approval_channel.in_(MEMORY_APPROVAL_CHANNELS),
            ),
            and_(
                MemoryRecord.origin == "legacy",
                MemoryRecord.approved_by.is_(None),
                MemoryRecord.approved_at.is_(None),
                MemoryRecord.approval_channel.is_(None),
            ),
        ),
    )


def private_memory_proposal_predicate(
    context: OrgContext, shared: Collection[UUID] = ()
) -> ColumnElement[bool]:
    return and_(
        private_scope_predicate(MemoryProposal, context),
        _agent_parent(MemoryProposal.agent_id, MemoryProposal, context, shared),
        _source_conversation(MemoryProposal.conversation_id, MemoryProposal, context, shared),
    )


def memory_owned_by(model: Any, context: OrgContext, *, column: str = "user_id") -> ColumnElement:
    """Plan 15: rows of ``model`` the person owns in this company (``column`` = the owner).

    For the memory lifecycle (export, delete, erasures, activity) where the person acts on
    their own rows only; shared-agent visibility is not involved.
    """
    return and_(getattr(model, column) == context.user_id, model.tenant_id == context.tenant_id)
