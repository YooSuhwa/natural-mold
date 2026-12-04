"""One success-only transaction commits the authorized command and its public effects."""

from collections.abc import Awaitable, Callable, Iterator
from dataclasses import dataclass
from typing import Annotated, TypedDict
from uuid import UUID

from ag_ui.core import (
    CustomEvent,
    RunAgentInput,
    RunFinishedEvent,
    RunFinishedSuccessOutcome,
    RunStartedEvent,
)
from ag_ui.encoder import EventEncoder
from fastapi.responses import StreamingResponse
from pydantic import Field, TypeAdapter
from pydantic import ValidationError as ModelValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.authz.organization_execution_gateway import lock_room_command
from app.authz.room_access import room_not_found
from app.authz.service import AuthzService
from app.exceptions import AppError, ValidationError
from app.models.room_journal import RoomCommandReceipt
from app.schemas.room_answer_command import RoomAnswer
from app.schemas.room_followup import RoomFollowup
from app.schemas.room_message_commands import RoomMessageCommand, RoomPost
from app.schemas.room_metadata_commands import RoomInstructionsCommand, RoomSettingCommand
from app.schemas.room_publish_command import RoomPublish
from app.services.ag_ui_control_commands import CONTROL_RECEIPT_EVENT, CONTROL_RUN_PREFIX
from app.services.room_answer_access import (
    CheckedAnswerAccess,
    authorize_room_answer,
    prepare_room_answer_access,
)
from app.services.room_assignment_status_journal import project_initial_room_statuses
from app.services.room_journal import claim_command, command_digests, finish_command, lookup_command
from app.services.room_message_command_access import authorize_message_command, command_period
from app.services.room_message_commands import apply_message, prepare_message
from app.services.room_metadata import (
    apply_room_metadata,
    authorize_room_metadata,
    prepare_room_metadata,
)
from app.services.room_reply_anchors import CheckedReply, prepare_reply_anchor
from app.services.room_result_release_access import (
    CheckedPublishAccess,
    authorize_room_publish,
    prepare_room_publish_access,
)
from app.services.room_routing_choices import RoomCloseRequest, close_request, pending_request
from app.services.room_task_controls import (
    RoomTaskControl,
    authorize_task_control,
    execute_task_control,
    task_control_starts_work,
)

type Command = (
    RoomMessageCommand
    | RoomSettingCommand
    | RoomPublish
    | RoomCloseRequest
    | RoomTaskControl
    | RoomAnswer
    | RoomFollowup
)
_COMMAND = TypeAdapter(Annotated[Command, Field(discriminator="operation")])
type Apply = Callable[[RoomCommandReceipt], Awaitable[dict[str, object]]]


@dataclass(frozen=True, slots=True)
class _CommandReferences:
    reply: CheckedReply | None
    publish: CheckedPublishAccess | None
    answer: CheckedAnswerAccess | None


class _ReceiptKey(TypedDict):
    room_id: UUID
    command_id: UUID
    operation: str
    payload: dict[str, object]
    member_period_id: UUID


def _invalid() -> ValidationError:
    return ValidationError("ROOM_COMMAND_INVALID", "룸 명령 형식과 대상을 확인해 주세요.")


def _parse(room_id: UUID, wire: RunAgentInput) -> Command:
    props = wire.forwarded_props
    if (
        wire.thread_id != str(room_id)
        or wire.protocol_version != "1.0"
        or wire.parent_run_id is not None
        or wire.resume is not None
        or wire.model_extra
        or wire.messages
        or wire.state != {}
        or wire.tools
        or wire.context
        or not isinstance(props, dict)
        or set(props) != {"moldy"}
    ):
        raise _invalid()
    try:
        command = _COMMAND.validate_python(props["moldy"])
    except ModelValidationError:
        raise _invalid() from None
    if wire.run_id != f"{CONTROL_RUN_PREFIX}{command.operation}:{command.client_request_id}":
        raise _invalid()
    return command


def _payload(command: Command) -> dict[str, object]:
    fields = command.model_dump(mode="json", by_alias=True)
    if (
        isinstance(command, RoomInstructionsCommand)
        and "file_version_ids" not in command.model_fields_set
    ):
        # Missing keeps the previous version's material. An explicit [] removes it.
        fields.pop("fileVersionIds")
    if isinstance(command, RoomPost):
        if command.builder_return_session_id is None:
            fields.pop("builderReturnSessionId")
        if not command.request_agent:
            # Existing post receipts were signed before this optional intent existed.
            fields.pop("requestAgent")
        fields["recipientIds"] = [
            r.model_dump(mode="json")
            for r in sorted(command.recipient_ids, key=lambda r: (r.kind, r.id))
        ]
        fields["fileVersionIds"] = [str(x) for x in sorted(command.file_version_ids)]
    return fields


async def _authorize(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: Command,
    refs: _CommandReferences,
) -> UUID:
    if isinstance(command, RoomCloseRequest):
        return (await pending_request(db, actor, authz, room_id, command.task_id)).member_period_id
    if isinstance(command, RoomMessageCommand):
        return (
            await authorize_message_command(
                db, actor, authz, room_id, command, reply_anchor=refs.reply
            )
        ).period_id
    if isinstance(command, RoomAnswer):
        return await authorize_room_answer(db, actor, authz, room_id, command, checked=refs.answer)
    if isinstance(command, RoomFollowup):
        from app.services.room_followups import authorize_room_followup

        return await authorize_room_followup(db, actor, authz, room_id, command)
    if isinstance(command, RoomSettingCommand):
        return await authorize_room_metadata(db, actor, authz, room_id, command)
    if isinstance(command, RoomPublish):
        await authorize_room_publish(db, actor, authz, room_id, command, refs.publish)
    else:
        await authorize_task_control(db, actor, room_id, command, authz=authz, replay=True)
    return await command_period(db, actor, room_id, authz)


async def _prepare(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    command: Command,
    digest: str,
    refs: _CommandReferences,
) -> Apply:
    if isinstance(command, RoomCloseRequest):

        async def close(_receipt: RoomCommandReceipt) -> dict[str, object]:
            return await close_request(db, actor, authz, room_id, command)

        return close
    if isinstance(command, RoomMessageCommand):
        access = await authorize_message_command(
            db, actor, authz, room_id, command, reply_anchor=refs.reply
        )
        prepared = await prepare_message(db, actor, authz, room_id, command, access, digest)

        async def write_message(receipt: RoomCommandReceipt) -> dict[str, object]:
            current = await authorize_message_command(
                db, actor, authz, room_id, command, reply_anchor=refs.reply
            )
            return await apply_message(
                db, actor, authz, room_id, command, current, prepared, receipt
            )

        return write_message
    if isinstance(command, RoomAnswer):
        from app.services.room_answer_commands import apply_room_answer, prepare_room_answer

        answer = await prepare_room_answer(
            db, actor, authz, room_id, command, command_digest=digest
        )

        async def write_answer(receipt: RoomCommandReceipt) -> dict[str, object]:
            return await apply_room_answer(db, actor, authz, room_id, command, answer, receipt)

        return write_answer
    if isinstance(command, RoomFollowup):
        from app.services.room_followups import apply_room_followup, prepare_room_followup

        instruction = await prepare_room_followup(
            db, actor, authz, room_id, command, command_digest=digest
        )

        async def write_followup(receipt: RoomCommandReceipt) -> dict[str, object]:
            return await apply_room_followup(
                db, actor, authz, room_id, command, instruction, receipt
            )

        return write_followup
    if isinstance(command, RoomSettingCommand):
        setting = await prepare_room_metadata(
            db, actor, authz, room_id, command, command_digest=digest
        )

        async def write_setting(receipt: RoomCommandReceipt) -> dict[str, object]:
            return dict(
                await apply_room_metadata(db, actor, authz, room_id, command, setting, receipt)
            )

        return write_setting
    if isinstance(command, RoomPublish):
        from app.services.room_result_commands import apply_room_publish, prepare_room_publish

        final = await prepare_room_publish(db, actor, authz, room_id, command, refs.publish)

        async def publish(receipt: RoomCommandReceipt) -> dict[str, object]:
            return await apply_room_publish(
                db, actor, authz, room_id, command, final, refs.publish, receipt
            )

        return publish

    if task_control_starts_work(command):
        from app.conversation_gate.room_text import require_room_text_workers

        await db.rollback()
        await require_room_text_workers()

    async def control(receipt: RoomCommandReceipt) -> dict[str, object]:
        return await execute_task_control(db, actor, room_id, command, authz=authz)

    return control


def _receipt_stream(thread_id: str, run_id: str, value: dict[str, object]) -> Iterator[str]:
    encoder = EventEncoder()
    yield encoder.encode(
        RunStartedEvent(thread_id=thread_id, run_id=run_id, protocol_version="1.0")
    )
    yield encoder.encode(CustomEvent(name=CONTROL_RECEIPT_EVENT, value=value))
    yield encoder.encode(
        RunFinishedEvent(thread_id=thread_id, run_id=run_id, outcome=RunFinishedSuccessOutcome())
    )


async def submit_room_command(
    db: AsyncSession,
    actor: OrgContext,
    authz: AuthzService,
    room_id: UUID,
    run_input: RunAgentInput,
) -> StreamingResponse:
    command = _parse(room_id, run_input)
    payload = _payload(command)
    refs = _CommandReferences(
        answer=await prepare_room_answer_access(db, actor, authz, room_id, command)
        if isinstance(command, RoomAnswer)
        else None,
        reply=await prepare_reply_anchor(db, actor, authz, room_id, command)
        if isinstance(command, RoomPost) and command.reply_to_message_id
        else None,
        publish=await prepare_room_publish_access(db, actor, authz, room_id, command)
        if isinstance(command, RoomPublish)
        else None,
    )
    period_id = await _authorize(db, actor, authz, room_id, command, refs)
    key: _ReceiptKey = {
        "room_id": room_id,
        "command_id": command.client_request_id,
        "operation": command.operation,
        "payload": payload,
        "member_period_id": period_id,
    }
    receipt = await lookup_command(db, actor, **key)
    apply = None
    completed_during_preflight = False
    if receipt is None:
        digest = command_digests(actor, **key).select(None)[1]
        try:
            apply = await _prepare(db, actor, authz, room_id, command, digest, refs)
        except AppError:
            # A concurrent copy may have satisfied this very intent and changed its
            # target version or closed its wait after our first authorized lookup.
            await db.rollback()
            if await _authorize(db, actor, authz, room_id, command, refs) != period_id:
                raise room_not_found() from None
            receipt = await lookup_command(db, actor, **key)
            if receipt is None:
                raise
            completed_during_preflight = True
    # Replay references can reveal a thread or a private wait; recheck them
    # under the same lock used by edits, moderation and policy publication.
    if (
        apply is not None
        or completed_during_preflight
        or refs.reply is not None
        or refs.publish is not None
        or refs.answer is not None
    ):
        # Also release preflight read transactions for body-free commands.
        if db.in_transaction():
            await db.rollback()
        await lock_room_command(db, actor, room_id)
        if await _authorize(db, actor, authz, room_id, command, refs) != period_id:
            raise room_not_found()
        if apply is None:
            receipt = await lookup_command(db, actor, **key)
            if receipt is None:
                raise room_not_found()
        else:
            receipt, replayed = await claim_command(db, actor, **key)
            if not replayed:
                await finish_command(db, receipt, await apply(receipt))
                if (
                    isinstance(command, RoomPost)
                    and command.ids("agent")
                    and command.aggregate_agent_id is None
                ):
                    await project_initial_room_statuses(db, actor, receipt)
    if receipt is None or receipt.result is None:
        raise _invalid()
    value = {
        "operation": command.operation,
        "clientRequestId": str(command.client_request_id),
        "receiptId": str(receipt.id),
        "status": "accepted",
        **receipt.result,
    }
    await db.commit()
    if isinstance(command, RoomPost) and command.request_agent:
        from app.services.room_request_routing import recommend_after_commit

        await recommend_after_commit(db, actor, authz, room_id, UUID(str(value["taskId"])))
    return StreamingResponse(
        _receipt_stream(str(room_id), run_input.run_id, value),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
    )
