"""Batched invalidation of previously proved assignment detail scopes."""

from __future__ import annotations

import hashlib
from collections.abc import Collection
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import String, and_, cast, literal_column, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.approval_scope import active_agent_stop
from app.models.agent import Agent
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.models.conversation_run_input import ConversationRunInput
from app.models.emergency_stop import EmergencyStop
from app.models.room import RoomAgent, RoomMemberPeriod
from app.models.room_journal import RoomCommandReceipt, RoomEvent, RoomMessageVersion
from app.models.room_work import RoomAssignment, RoomMessage, RoomRequest, RoomTask
from app.models.room_work_execution import RoomAssignmentRun, RoomDelivery, RoomExecutionBinding
from app.security import key_provider
from app.services.room_timeline_stream import RoomStreamKey


@dataclass(frozen=True, slots=True)
class RoomDetailHint:
    requester: UUID
    period: UUID
    agent: UUID
    owner: UUID
    revision: bytes


async def room_detail_hints(
    db: AsyncSession,
    key: RoomStreamKey,
    assignments: Collection[UUID],
) -> dict[UUID, RoomDetailHint]:
    """One source check for all active details. An absent hint always requires exact proof.

    An opening reads this before its full, actor-specific proof in the same repeatable-read
    transaction. PostgreSQL's row versions detect updates to the signed publication and
    its physical execution without fetching their bodies, secrets, or checkpoint data.
    """
    if not assignments or db.get_bind().dialect.name != "postgresql":
        return {}
    a, req, task, msg = RoomAssignment, RoomRequest, RoomTask, RoomMessage
    rev, receipt, journal = RoomMessageVersion, RoomCommandReceipt, RoomEvent
    link, binding, conv, run = (
        RoomAssignmentRun,
        RoomExecutionBinding,
        Conversation,
        ConversationRun,
    )
    latest = (
        select(link.id)
        .where(
            link.assignment_id == a.id,
            link.request_id == a.request_id,
            link.room_id == key.room_id,
            link.org_id == key.org_id,
            link.tenant_id == key.tenant_id,
        )
        .order_by(link.request_run_number.desc())
        .limit(1)
        .correlate(a)
        .scalar_subquery()
    )
    stopped = (
        select(EmergencyStop.id)
        .where(active_agent_stop(key.tenant_id, Agent.id, Agent.user_id))
        .exists()
    )
    # Each source's primary key distinguishes two rows written by the same transaction.
    # Only the token for the current revision (and latest physical link) matters.
    room_sources = (a, req, task, msg, rev, receipt, journal, RoomAgent, RoomMemberPeriod)
    sources = (*room_sources, Agent, link, binding, conv, run, ConversationRunInput, RoomDelivery)
    versions = [
        col
        for model in sources
        for col in (model.id, cast(literal_column(f"{model.__tablename__}.xmin"), String))
    ]
    query = (
        select(
            a.id, req.requester_user_id, req.member_period_id, Agent.id, Agent.user_id, *versions
        )
        .select_from(a)
        .join(req, req.id == a.request_id)
        .join(task, task.id == a.task_id)
        .join(msg, msg.id == req.message_id)
        .join(RoomMemberPeriod, RoomMemberPeriod.id == req.member_period_id)
        .join(rev, and_(rev.message_id == msg.id, rev.version == msg.current_version))
        .join(receipt, receipt.id == rev.receipt_id)
        .join(
            journal,
            and_(
                journal.origin_id == receipt.id,
                journal.origin_kind == "command",
                journal.ordinal == 0,
                journal.frame == 0,
                journal.message_id == msg.id,
                journal.message_version == rev.version,
                journal.request_id == req.id,
            ),
        )
        .join(RoomAgent, RoomAgent.id == a.room_agent_id)
        .join(Agent, Agent.id == a.agent_id)
        .outerjoin(link, link.id == latest)
        .outerjoin(
            binding,
            and_(
                binding.id == link.binding_id,
                binding.room_id == key.room_id,
                binding.org_id == key.org_id,
                binding.tenant_id == key.tenant_id,
            ),
        )
        .outerjoin(
            conv,
            and_(
                conv.id == binding.conversation_id,
                conv.org_id == key.org_id,
                conv.tenant_id == key.tenant_id,
            ),
        )
        .outerjoin(
            run,
            and_(run.id == link.run_id, run.org_id == key.org_id, run.tenant_id == key.tenant_id),
        )
        .outerjoin(
            ConversationRunInput,
            and_(
                ConversationRunInput.id == link.input_id,
                ConversationRunInput.conversation_id == conv.id,
            ),
        )
        .outerjoin(
            RoomDelivery,
            and_(
                RoomDelivery.input_id == ConversationRunInput.id,
                RoomDelivery.assignment_id == a.id,
                RoomDelivery.org_id == key.org_id,
                RoomDelivery.tenant_id == key.tenant_id,
                RoomDelivery.room_id == key.room_id,
            ),
        )
        .where(
            a.id.in_(set(assignments)),
            ~stopped,
            *(m.room_id == key.room_id for m in room_sources),
            *(m.tenant_id == key.tenant_id for m in (*room_sources, Agent)),
            *(m.org_id == key.org_id for m in (*room_sources, Agent)),
        )
    )
    # If the keyring is unavailable or changes, a previously signed anchor must be proved again.
    try:
        key_ids = tuple(k.key_id for k in key_provider.get_keys())
    except RuntimeError:
        return {}
    result: dict[UUID, RoomDetailHint] = {}
    for assignment, requester, period, agent, owner, *tokens in await db.execute(query):
        revision = hashlib.sha256("|".join(map(str, (*tokens, *key_ids))).encode()).digest()
        result[assignment] = RoomDetailHint(requester, period, agent, owner, revision)
    return result
