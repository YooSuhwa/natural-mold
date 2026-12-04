"""Verify the fixed owner's explicit connection set and the enrolled Room membership."""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.room_access import authorize_room, room_not_found
from app.authz.room_execution_actor import load_room_work_actor, require_room_writable
from app.authz.scoping import private_scope_predicate
from app.authz.service import AuthzService
from app.chat_recovery.identity import recovery_digest
from app.exceptions import AppError
from app.models.credential import Credential
from app.models.room_automation import RoomAutomation, RoomAutomationEvent
from app.models.room_work import RoomAssignment, RoomRequest
from app.schemas.room_automation import RoomConnectionOption, RoomTiming
from app.security.ag_ui_delivery_envelope import DeliveryIdentity
from app.services.room_metadata_reads import publish_room_labels
from app.services.room_work_consent import room_connection_terms
from app.workflows.starts import check_timing, next_fire


def grant_error() -> AppError:
    return AppError(
        "ROOM_AUTOMATION_GRANT_CHANGED", "고정 담당자와 허용 연결을 다시 확인해 주세요.", 409
    )


def instruction_identity(row: RoomAutomation) -> DeliveryIdentity:
    return DeliveryIdentity(
        row.tenant_id,
        row.org_id,
        row.user_id,
        row.room_id,
        str(row.id),
        row.agent_id,
        row.kind,
        None,
        str(row.member_period_id),
        purpose="room_automation.instruction.v1",
    )


def next_schedule(timing: RoomTiming, after: datetime) -> datetime | None:
    fire = next_fire(
        timing.kind, timing.config, timing.timezone, after.astimezone(UTC).replace(tzinfo=None)
    )
    return fire.replace(tzinfo=UTC) if fire else None


def normalize_schedule(timing: RoomTiming) -> RoomTiming:
    return timing.model_copy(
        update={"config": check_timing(timing.kind, timing.config, timing.timezone)}
    )


async def _connection_terms(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    agent_id: UUID,
    budget: Decimal | None,
    authz: AuthzService,
) -> tuple[UUID, UUID, dict[str, object]]:
    await authorize_room(db, actor, room_id, "can_manage_work", authz=authz)
    state = await load_room_work_actor(db, actor, room_id, agent_id, authz)
    require_room_writable(state)
    if state.agent.identity_mode != "fixed" or state.agent.user_id != actor.user_id:
        raise room_not_found()
    terms = await room_connection_terms(
        db, actor, room_id, state.agent, budget, authz=authz, unattended=True
    )
    return state.period.id, state.roster.id, terms


async def connection_options(
    db: AsyncSession, actor: OrgContext, room_id: UUID, agent_id: UUID, authz: AuthzService
) -> list[RoomConnectionOption]:
    async def snapshot() -> tuple[UUID, UUID, list[RoomConnectionOption]]:
        period, roster, terms = await _connection_terms(db, actor, room_id, agent_id, None, authz)
        eligible, required = _select_connections(terms, actor, None)
        rows = await db.execute(
            select(Credential.id, Credential.name)
            .where(Credential.id.in_(eligible | required), Credential.tenant_id == actor.tenant_id)
            .order_by(Credential.name, Credential.id)
        )
        return (
            period,
            roster,
            [
                RoomConnectionOption(id=key, name=name, required=key in required)
                for key, name in rows
            ],
        )

    before = await snapshot()
    options = before[2]
    async with publish_room_labels(db, actor, [row.name for row in options]) as labels:
        if before != await snapshot():
            raise grant_error()
        return [row.model_copy(update={"name": labels[row.name]}) for row in options]


def _select_connections(
    terms: dict[str, object], actor: OrgContext, allowed: set[UUID] | None
) -> tuple[set[UUID], set[UUID]]:
    actors = terms["actors"]
    if not isinstance(actors, list):
        raise grant_error()
    eligible: set[UUID] = set()
    required: set[UUID] = set()
    for member in actors:
        if member["identity_mode"] != "fixed" or member["credential_subject_user_id"] != str(
            actor.user_id
        ):
            raise grant_error()
        for model in member["models"]:
            candidates = model["credential_candidates"]
            eligible.update(UUID(candidate["id"]) for candidate in candidates)
            if allowed is not None:
                model["credential_candidates"] = [c for c in candidates if UUID(c["id"]) in allowed]
            if model["input_unit_price"] is None or model["output_unit_price"] is None:
                raise grant_error()
            if (
                model is member["models"][0]
                and not model["keyless"]
                and not model["credential_candidates"]
            ):
                raise grant_error()
        for resource in member["connections"]:
            if binding := resource.get("credential"):
                required.add(UUID(binding["id"]))
            required.update(
                UUID(c["credential_id"])
                for c in resource.get("credentials", [])
                if c.get("credential_id")
            )
    return eligible, required


async def grant_terms(
    db: AsyncSession,
    actor: OrgContext,
    room_id: UUID,
    agent_id: UUID,
    allowed: set[UUID],
    budget: Decimal,
    authz: AuthzService,
) -> tuple[UUID, UUID, str]:
    period, roster, terms = await _connection_terms(db, actor, room_id, agent_id, budget, authz)
    eligible, required = _select_connections(terms, actor, allowed)
    if not required <= allowed <= eligible | required:
        raise grant_error()
    return (
        period,
        roster,
        recovery_digest(actor.tenant_id, "room-automation-grant", terms),
    )


async def execution_grant(
    db: AsyncSession,
    request: RoomRequest,
    assignment: RoomAssignment,
    *,
    executing: bool,
) -> RoomAutomation:
    event = RoomAutomationEvent
    grant = await db.scalar(
        select(RoomAutomation)
        .join(event, event.automation_id == RoomAutomation.id)
        .where(
            event.id == request.automation_event_id,
            event.room_id == request.room_id,
            RoomAutomation.room_id == request.room_id,
            private_scope_predicate(
                RoomAutomation,
                OrgContext(
                    tenant_id=request.tenant_id,
                    org_id=request.org_id,
                    user_id=request.requester_user_id,
                ),
            ),
            RoomAutomation.member_period_id == request.member_period_id,
            RoomAutomation.room_agent_id == assignment.room_agent_id,
            RoomAutomation.agent_id == assignment.agent_id,
        )
        .execution_options(populate_existing=True)
    )
    if (
        grant is None
        or assignment.identity_mode != "fixed"
        or assignment.credential_subject_user_id != grant.user_id
    ):
        raise room_not_found()
    if (
        executing
        and grant.status != "active"
        and not (grant.kind == "schedule" and grant.status == "finished")
    ):
        raise room_not_found()
    return grant
