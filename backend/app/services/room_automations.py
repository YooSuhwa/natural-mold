"""Manage Room triggers and admit each immutable occurrence through the ordinary Room queue."""

import hashlib
import hmac
import secrets
from datetime import UTC, datetime
from uuid import UUID, uuid4, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_access import authorize_room, room_not_found, rooms_multiplayer
from app.authz.room_agent_scope import live_room_agent_predicate
from app.authz.room_work_provenance_scope import room_execution_period
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.chat_recovery.identity import recovery_digest
from app.conversation_gate.room_text import read_room_text_policy, require_room_control_workers
from app.conversation_gate.stream_text import checked_message_text
from app.database import platform_session
from app.models.agent import Agent
from app.models.room import RoomAgent
from app.models.room_automation import RoomAutomation, RoomAutomationEvent
from app.models.room_work import RoomRequest
from app.schemas.room_automation import (
    CreatedRoomAutomation,
    RoomAutomationCreate,
    RoomAutomationReceipt,
    RoomAutomationView,
    RoomTiming,
)
from app.schemas.room_message_commands import RoomPost
from app.security.ag_ui_delivery_envelope import admit_private_delivery, open_delivery
from app.services.room_assignment_status_journal import project_initial_room_statuses
from app.services.room_automation_grants import (
    grant_error,
    grant_terms,
    instruction_identity,
    next_schedule,
    normalize_schedule,
)
from app.services.room_journal import claim_command, command_digests, finish_command
from app.services.room_message_command_access import authorize_message_command
from app.services.room_message_commands import apply_message, prepare_message
from app.services.room_metadata_reads import publish_room_labels


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


async def list_owned(
    db: AsyncSession, actor: OrgContext, room_id: UUID, authz: AuthzService
) -> list[RoomAutomationView]:
    async def snapshot() -> list[RoomAutomationView]:
        await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
        rows = await db.scalars(
            select(RoomAutomation)
            .where(
                private_scope_predicate(RoomAutomation, actor),
                RoomAutomation.room_id == room_id,
                RoomAutomation.member_period_id.in_(
                    room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))
                ),
            )
            .order_by(RoomAutomation.created_at, RoomAutomation.id)
            .execution_options(populate_existing=True)
        )
        return [RoomAutomationView.model_validate(row) for row in rows]

    before = await snapshot()
    async with publish_room_labels(db, actor, [row.name for row in before]) as labels:
        if before != await snapshot():
            raise grant_error()
        return [row.model_copy(update={"name": labels[row.name]}) for row in before]


async def fixed_agents(
    db: AsyncSession, actor: OrgContext, room_id: UUID, authz: AuthzService
) -> list[UUID]:
    await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
    return list(
        await db.scalars(
            select(Agent.id)
            .join(RoomAgent, live_room_agent_predicate())
            .where(
                RoomAgent.room_id == room_id,
                private_scope_predicate(Agent, actor),
                Agent.identity_mode == "fixed",
                Agent.archived_at.is_(None),
            )
            .order_by(Agent.id)
        )
    )


async def recent_occurrences(
    db: AsyncSession, actor: OrgContext, room_id: UUID, authz: AuthzService
) -> list[RoomAutomationReceipt]:
    await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
    event = RoomAutomationEvent
    rows = await db.execute(
        select(RoomAutomation.id, event.id, RoomRequest.id, RoomRequest.message_id)
        .select_from(RoomAutomation)
        .join(event, event.automation_id == RoomAutomation.id)
        .join(RoomRequest, RoomRequest.automation_event_id == event.id)
        .where(
            private_scope_predicate(RoomAutomation, actor),
            RoomAutomation.room_id == room_id,
            event.room_id == room_id,
            RoomRequest.room_id == room_id,
            RoomRequest.requester_user_id == actor.user_id,
            RoomRequest.member_period_id == RoomAutomation.member_period_id,
            RoomAutomation.member_period_id.in_(
                room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))
            ),
        )
        .order_by(event.created_at.desc(), event.id)
        .limit(50)
    )
    return [
        RoomAutomationReceipt(
            automation_id=automation,
            occurrence_id=occurrence,
            request_id=request,
            message_id=message,
        )
        for automation, occurrence, request, message in rows
    ]


async def create(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    data: RoomAutomationCreate,
    authz: AuthzService,
) -> CreatedRoomAutomation:
    await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
    policy = await read_room_text_policy(db, actor.tenant_id)
    await db.rollback()
    name = await checked_message_text(policy, data.name.strip(), direction="ingress")
    instruction = await checked_message_text(policy, data.instruction.strip(), direction="ingress")
    await lock_room_command(db, actor, room_id)
    from app.conversation_gate.room_text import recheck_room_policy

    await recheck_room_policy(db, actor.tenant_id, policy)
    period, roster, pin = await grant_terms(
        db,
        actor,
        room_id,
        data.agent_id,
        set(data.allowed_credential_ids),
        data.max_cost_usd,
        authz,
    )
    schedule = normalize_schedule(data.schedule) if data.schedule else None
    key = secrets.token_urlsafe(32) if data.kind == "webhook" else None
    row = RoomAutomation(
        id=uuid4(),
        org_id=actor.org_id,
        tenant_id=actor.tenant_id,
        user_id=actor.user_id,
        room_id=room_id,
        member_period_id=period,
        room_agent_id=roster,
        agent_id=data.agent_id,
        name=name,
        kind=data.kind,
        status="active",
        schedule=schedule.model_dump() if schedule else None,
        next_fire_at=next_schedule(schedule, datetime.now(UTC)) if schedule else None,
        token_hash=token_hash(key) if key else None,
        consent_digest=pin,
        allowed_credential_ids=sorted(str(k) for k in data.allowed_credential_ids),
        max_cost_usd=data.max_cost_usd,
    )
    row.instruction_encrypted = await admit_private_delivery(
        db, instruction_identity(row), instruction
    )
    db.add(row)
    await db.flush()
    return CreatedRoomAutomation(
        automation=RoomAutomationView.model_validate(row).model_copy(update={"name": None}),
        token=key,
    )


async def stop(
    db: AsyncSession, actor: OrgContext, room_id: UUID, automation_id: UUID, authz: AuthzService
) -> RoomAutomationView:
    await lock_room_command(db, actor, room_id)
    await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
    row = await db.scalar(
        select(RoomAutomation)
        .where(
            private_scope_predicate(RoomAutomation, actor),
            RoomAutomation.id == automation_id,
            RoomAutomation.room_id == room_id,
            RoomAutomation.member_period_id.in_(
                room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(authz))
            ),
        )
        .with_for_update()
    )
    if row is None:
        raise room_not_found()
    row.status = "revoked" if row.kind == "webhook" else "paused"
    row.next_fire_at = row.token_hash = None
    await db.flush()
    return RoomAutomationView.model_validate(row).model_copy(update={"name": None})


async def locate_webhook(automation_id: UUID, bearer: str) -> OrgContext:
    async with platform_session("rooms.webhook_lookup") as db:
        result = (
            await db.execute(
                select(
                    RoomAutomation.org_id,
                    RoomAutomation.tenant_id,
                    RoomAutomation.user_id,
                    RoomAutomation.token_hash,
                ).where(
                    RoomAutomation.id == automation_id,
                    RoomAutomation.kind == "webhook",
                    RoomAutomation.status == "active",
                )
            )
        ).one_or_none()
    if (
        not hmac.compare_digest(
            token_hash(bearer),
            result.token_hash if result and result.token_hash else token_hash(""),
        )
        or result is None
        or not bearer
    ):
        raise room_not_found()
    return OrgContext(org_id=result.org_id, tenant_id=result.tenant_id, user_id=result.user_id)


async def fire(
    db: AsyncSession,
    actor: OrgContext,
    automation_id: UUID,
    key: str,
    authz: AuthzService,
    *,
    bearer: str | None = None,
    scheduled: datetime | None = None,
) -> RoomAutomationReceipt:
    source = select(RoomAutomation).where(
        RoomAutomation.id == automation_id, private_scope_predicate(RoomAutomation, actor)
    )
    first = await db.scalar(source)
    if first is None:
        raise room_not_found()
    room_id, agent_id, period = first.room_id, first.agent_id, first.member_period_id
    event_key = recovery_digest(
        actor.tenant_id, "room-trigger-occurrence", [str(automation_id), key]
    )
    event_id = uuid5(automation_id, event_key)

    async def valid(row: RoomAutomation) -> bool:
        if (
            row.kind == "schedule"
            and scheduled is not None
            and row.status in ("active", "finished")
        ):
            due = row.next_fire_at
            if due is not None and due.tzinfo is None:
                due = due.replace(tzinfo=UTC)
            if due == scheduled and scheduled <= datetime.now(UTC):
                return True
            return (
                await db.scalar(
                    select(RoomAutomationEvent.id).where(
                        RoomAutomationEvent.id == event_id,
                        RoomAutomationEvent.automation_id == row.id,
                        RoomAutomationEvent.room_id == row.room_id,
                    )
                )
                is not None
            )
        if row.status != "active":
            return False
        if row.kind == "webhook":
            return (
                bearer is not None
                and bool(row.token_hash)
                and hmac.compare_digest(token_hash(bearer), row.token_hash or "")
            )
        return False

    if not await valid(first):
        raise room_not_found()
    await require_room_control_workers()
    await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
    body = await open_delivery(db, instruction_identity(first), first.instruction_encrypted)
    if not isinstance(body, str):
        raise grant_error()
    command = RoomPost.model_validate(
        {
            "operation": "room_post",
            "clientRequestId": event_id,
            "text": body,
            "recipientIds": [{"kind": "agent", "id": agent_id}],
        }
    )
    payload = {
        "automation": str(automation_id),
        "occurrence": str(event_id),
        "post": command.model_dump(mode="json", by_alias=True),
    }
    access = await authorize_message_command(db, actor, authz, room_id, command)
    digest = command_digests(
        actor,
        room_id=room_id,
        command_id=event_id,
        operation="room_post",
        payload=payload,
        member_period_id=period,
    ).select(None)[1]
    prepared = await prepare_message(db, actor, authz, room_id, command, access, digest)
    await lock_room_command(db, actor, room_id)
    row = await db.scalar(source.with_for_update().execution_options(populate_existing=True))
    if row is None or not await valid(row):
        raise room_not_found()
    current = await grant_terms(
        db,
        actor,
        room_id,
        agent_id,
        {UUID(i) for i in row.allowed_credential_ids},
        row.max_cost_usd,
        authz,
    )
    if current != (row.member_period_id, row.room_agent_id, row.consent_digest):
        raise grant_error()
    access = await authorize_message_command(db, actor, authz, room_id, command)
    if access.period_id != period:
        raise room_not_found()
    receipt, replay = await claim_command(
        db,
        actor,
        room_id=room_id,
        command_id=event_id,
        operation="room_post",
        payload=payload,
        member_period_id=period,
    )
    if not replay:
        event = RoomAutomationEvent(
            id=event_id,
            room_id=room_id,
            org_id=actor.org_id,
            tenant_id=actor.tenant_id,
            automation_id=automation_id,
            key_digest=event_key,
        )
        db.add(event)
        await db.flush()
        result = await apply_message(
            db, actor, authz, room_id, command, access, prepared, receipt, automation=(event, row)
        )
        await finish_command(db, receipt, result)
        await project_initial_room_statuses(db, actor, receipt)
        if scheduled:
            row.next_fire_at = next_schedule(
                RoomTiming.model_validate(row.schedule), max(scheduled, datetime.now(UTC))
            )
            if row.next_fire_at is None:
                row.status = "finished"
    root = await db.scalar(
        select(RoomRequest).where(
            RoomRequest.automation_event_id == event_id,
            RoomRequest.room_id == room_id,
            RoomRequest.requester_user_id == actor.user_id,
        )
    )
    if root is None:
        raise room_not_found()
    return RoomAutomationReceipt(
        automation_id=automation_id,
        occurrence_id=event_id,
        request_id=root.id,
        message_id=root.message_id,
    )
