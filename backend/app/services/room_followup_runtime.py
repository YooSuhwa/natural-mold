"""An executing Room graph advertises support under its own current run fence."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.room_execution_context import RoomExecutionContext
from app.chat_recovery.fence import RunOwnershipLost, current_run_fence, lock_run_fence
from app.conversation_runs.room_controls import ROOM_CONTROL_METADATA_KEY, supports_room_controls
from app.feature_settings import CHAT_STEER
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_request_digest import ag_ui_request_digest

_HANDLER_KEY = "room_followup_handler"


def _handler_marker(run: ConversationRun) -> str | None:
    if not run.owner_token or not run.worker_instance_id or run.owner_generation <= 0:
        return None
    return ag_ui_request_digest(
        [
            "room-followup-handler.v1",
            str(run.id),
            run.worker_instance_id,
            run.owner_generation,
            str(run.owner_token),
        ]
    )


def running_followup_handler(run: ConversationRun) -> bool:
    metadata = run.metadata_json or {}
    marker = _handler_marker(run)
    return (
        supports_room_controls(metadata.get(ROOM_CONTROL_METADATA_KEY))
        and marker is not None
        and metadata.get(_HANDLER_KEY) == marker
    )


async def register_followup_runtime(
    db: AsyncSession, context: RoomExecutionContext, run_id: UUID | None
) -> None:
    if not supports_room_controls(context.control_version):
        return
    fence = current_run_fence()
    if fence is None:
        # A non-owning builder or read-only replay cannot advertise a live receiver.
        return
    if (
        run_id is None
        or run_id != context.run_id
        or run_id != fence.run_id
        or context.conversation_id != fence.conversation_id
        or (context.tenant_id, context.org_id, context.user_id)
        != (fence.tenant.tenant_id, fence.tenant.org_id, fence.tenant.user_id)
    ):
        raise RunOwnershipLost("Room instructions require the current runtime owner")
    run = await lock_run_fence(db, fence)
    if run.captured_feature(CHAT_STEER) is not True:
        return
    marker = _handler_marker(run)
    metadata = run.metadata_json or {}
    if marker is None or not supports_room_controls(metadata.get(ROOM_CONTROL_METADATA_KEY)):
        raise RunOwnershipLost("Room instruction support changed")
    if metadata.get(_HANDLER_KEY) != marker:
        run.metadata_json = {**metadata, _HANDLER_KEY: marker}
        await db.flush()
