"""Write a room operation's audit row in the mutation transaction."""

from uuid import UUID, uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.room import Room
from app.services import audit_service


async def record_room_event(
    db: AsyncSession,
    room: Room,
    actor_id: UUID | None,
    action: str,
    metadata: dict[str, object] | None = None,
) -> None:
    await audit_service.record_event(
        db,
        actor_type="user" if actor_id is not None else "system",
        actor_user_id=actor_id,
        owner_user_id=room.user_id,
        target_owner_user_id=room.user_id,
        action=action,
        target_type="room",
        target_id=room.id,
        outcome="success",
        tenant_id=room.tenant_id,
        org_id=room.org_id,
        request_id_override=str(uuid4()),
        metadata=metadata,
    )
