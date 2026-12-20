"""Accept an instruction without opening or selecting a conversation run."""

from collections.abc import Iterator
from typing import Annotated, Literal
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
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from pydantic import ValidationError as ModelValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.org_context import OrgContext
from app.exceptions import ConflictError, ValidationError
from app.models.ag_ui_command_receipt import AgUiCommandReceipt
from app.schemas.chat_resource_context import ChatResourceContextRequest
from app.schemas.conversation_child_task import ChildInstructionCreate, ChildInstructionText
from app.schemas.conversation_run_steer import (
    ConversationRunSteerCreate,
    SteerAttachment,
    SteerText,
)
from app.schemas.moldy import MainContext
from app.services.child_tasks_api import admit_child_instruction
from app.services.conversation_run_steers import submit_user_steer

CONTROL_RUN_PREFIX = "mctl1:"
CONTROL_RECEIPT_EVENT = "moldy.command_receipt"


class _Instruction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    request_id: UUID = Field(alias="requestId")


class _Steer(_Instruction):
    main: MainContext | None = None
    operation: Literal["steer"]
    target_run_id: UUID = Field(alias="targetRunId")
    text: SteerText
    queue_if_completed: bool = Field(default=False, alias="queueIfCompleted")
    attachment_ids: list[UUID] = Field(default_factory=list, max_length=10, alias="attachmentIds")
    resource_context: ChatResourceContextRequest | None = Field(
        default=None, alias="resourceContext"
    )


class _ChildInstruction(_Instruction):
    operation: Literal["child_instruction"]
    child_task_id: UUID = Field(alias="childTaskId")
    text: ChildInstructionText


_CONTROL = TypeAdapter(Annotated[_Steer | _ChildInstruction, Field(discriminator="operation")])


def _run_id(command: _Steer | _ChildInstruction) -> str:
    if isinstance(command, _ChildInstruction):
        return (
            f"{CONTROL_RUN_PREFIX}{command.operation}:{command.child_task_id}:{command.request_id}"
        )
    return f"{CONTROL_RUN_PREFIX}{command.operation}:{command.request_id}"


def _encode_receipt(
    run_input: RunAgentInput,
    command: _Steer | _ChildInstruction,
    receipt_id: UUID,
    status: str,
    steer_receipt: dict[str, object] | None,
) -> Iterator[str]:
    encoder = EventEncoder()
    yield encoder.encode(
        RunStartedEvent(
            thread_id=run_input.thread_id, run_id=run_input.run_id, protocol_version="1.0"
        )
    )
    yield encoder.encode(
        CustomEvent(
            name=CONTROL_RECEIPT_EVENT,
            value={
                "operation": command.operation,
                "requestId": str(command.request_id),
                "receiptId": str(receipt_id),
                "status": status,
                **({"receipt": steer_receipt} if steer_receipt is not None else {}),
            },
        )
    )
    yield encoder.encode(
        RunFinishedEvent(
            thread_id=run_input.thread_id,
            run_id=run_input.run_id,
            outcome=RunFinishedSuccessOutcome(),
        )
    )


async def submit_control_command(
    db: AsyncSession, conversation_id: UUID, context: OrgContext, run_input: RunAgentInput
) -> StreamingResponse | None:
    forwarded = run_input.forwarded_props
    props = forwarded if isinstance(forwarded, dict) else {}
    controls = props.get("moldy")
    operation = controls.get("operation") if isinstance(controls, dict) else None
    if operation not in ("steer", "child_instruction"):
        if run_input.run_id.startswith(CONTROL_RUN_PREFIX):
            raise ValidationError("AG_UI_INVALID_RUN_ID", "The run ID is reserved for instructions")
        return None
    if (
        run_input.thread_id != str(conversation_id)
        or run_input.protocol_version != "1.0"
        or run_input.resume
        or run_input.messages
        or run_input.tools
        or run_input.context
        or run_input.state != {}
        or set(props) != {"moldy"}
    ):
        raise ValidationError("AG_UI_INVALID_CONTROL", "Invalid instruction envelope")
    try:
        command = _CONTROL.validate_python(controls)
    except ModelValidationError as exc:
        raise ValidationError("AG_UI_INVALID_CONTROL", "Invalid instruction fields") from exc
    if run_input.run_id != _run_id(command):
        raise ValidationError("AG_UI_INVALID_RUN_ID", "The run ID must match the instruction")
    if await db.get(AgUiCommandReceipt, (conversation_id, run_input.run_id)) is not None:
        raise ConflictError("AG_UI_RUN_ID_CONFLICT", "The run ID is already in use")

    steer_receipt = None
    if isinstance(command, _Steer):
        payload = ConversationRunSteerCreate(
            client_request_id=command.request_id,
            text=command.text,
            queue_if_completed=command.queue_if_completed,
            attachments=[SteerAttachment(id=item) for item in command.attachment_ids],
            resource_context=(
                command.resource_context.model_dump(mode="json", exclude_none=True)["resources"]
                if command.resource_context is not None
                else None
            ),
        )
        receipt = await submit_user_steer(
            db, conversation_id, command.target_run_id, context, payload, main=command.main
        )
        receipt_id, status = receipt.id, receipt.status
        steer_receipt = receipt.model_dump(mode="json")
    else:
        _, instruction = await admit_child_instruction(
            db,
            conversation_id,
            command.child_task_id,
            context,
            ChildInstructionCreate(client_request_id=str(command.request_id), text=command.text),
        )
        receipt_id, status = instruction.id, instruction.status
        await db.commit()

    return StreamingResponse(
        _encode_receipt(run_input, command, receipt_id, status, steer_receipt),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-store"},
    )
