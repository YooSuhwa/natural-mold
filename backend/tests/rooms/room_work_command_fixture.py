"""Persisted work for command tests, with a manager who has no agent execution grants."""

from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.service import AuthzService
from app.feature_settings import ROOM_ALLOW_UNMEASURED_COST, with_feature
from app.models.authz import ResourceGrant
from app.models.model import Model
from app.models.organization import Tenant
from app.models.room_work import RoomAssignment
from app.models.room_work_command import RoomWorkCommand
from app.models.room_work_execution import RoomDelivery
from app.services.room_work import admit_room_request
from app.services.room_work_commands import (
    Operation,
    RoomCommandReceipt,
    advance_room_work_command,
    apply_room_work_command,
)
from tests.authz.d04_support import OTHER_USER_ID
from tests.authz.h01_support import tuples
from tests.authz.unit_scope_fixture import unit_context
from tests.conftest import TestSession
from tests.rooms.direct_work_fixture import (
    DirectWork,
    direct_work_authz,
    make_direct_message,
    make_direct_work,
)
from tests.rooms.member_period_fixture import seed_confirmed_membership


@dataclass(frozen=True)
class CommandWork:
    scene: DirectWork
    manager: OrgContext
    authz: AuthzService
    task_id: UUID
    original: UUID
    new_agent_id: UUID

    async def send(
        self,
        actor: OrgContext,
        operation: Operation,
        *,
        expected: UUID | None,
        target: UUID | None = None,
        proposal: UUID | None = None,
        key: UUID | None = None,
    ) -> RoomCommandReceipt:
        # Each call starts from the persisted state as a new command delivery would.
        async with TestSession() as db:
            receipt = await apply_room_work_command(
                db,
                actor,
                self.scene.room.id,
                self.task_id,
                expected_assignment_id=expected,
                operation=operation,
                client_request_id=key or uuid4(),
                target_agent_id=target,
                proposal_id=proposal,
                authz=self.authz,
            )
            await db.commit()
            return receipt

    async def advance(self, receipt: RoomCommandReceipt) -> None:
        async with TestSession() as db:
            await advance_room_work_command(db, receipt.id, authz=self.authz)
            await db.commit()
            command = await db.get_one(RoomWorkCommand, receipt.id)
            assert command.status == "applied"

    async def attempts(self) -> list[RoomAssignment]:
        async with TestSession() as db:
            return list(
                await db.scalars(
                    select(RoomAssignment)
                    .where(RoomAssignment.task_id == self.task_id)
                    .order_by(RoomAssignment.attempt_no)
                )
            )

    async def deliveries(self) -> list[UUID]:
        async with TestSession() as db:
            return list(
                await db.scalars(
                    select(RoomDelivery.id)
                    .where(RoomDelivery.task_id == self.task_id)
                    .order_by(RoomDelivery.id)
                )
            )


async def make_command_work(db: AsyncSession, *, strict_cost: bool = False) -> CommandWork:
    scene = await make_direct_work(db, agent_count=2)
    original, target = scene.agents
    if strict_cost:
        tenant = await db.get_one(Tenant, scene.actor.tenant_id)
        tenant.settings = with_feature(tenant.settings, ROOM_ALLOW_UNMEASURED_COST, False)
        model = await db.get_one(Model, original.model_id)
        model.cost_per_input_token = model.cost_per_output_token = Decimal("0")
        await db.flush()
    manager = unit_context(OTHER_USER_ID)
    room = scene.room
    db.add(
        ResourceGrant(
            tenant_id=room.tenant_id,
            org_id=room.org_id,
            resource_type="room",
            resource_id=room.id,
            relation="manager",
            principal_type="user",
            principal_id=manager.user_id,
        )
    )
    await seed_confirmed_membership(db, manager.user_id, room)
    message = await make_direct_message(db, room, scene.period, [original.id])
    await db.commit()
    request = await admit_room_request(
        db, scene.actor, message_id=message.id, agent_ids=[original.id], authz=scene.authz
    )
    await db.commit()
    first = (
        await db.scalars(select(RoomAssignment).where(RoomAssignment.request_id == request.id))
    ).one()
    ref = f"room:{room.id}"
    # Only the requester holds can_run on either agent.
    rights = tuples(manager.user_id, ("can_view", ref), ("can_manage_work", ref)) | tuples(
        scene.actor.user_id, ("can_archive", ref)
    )
    return CommandWork(
        scene,
        manager,
        direct_work_authz(room, scene.agents, extra=rights),
        first.task_id,
        first.id,
        target.id,
    )
