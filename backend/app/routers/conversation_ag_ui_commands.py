"""Standard AG-UI POST for the authenticated conversation actor."""

from __future__ import annotations

from uuid import UUID

from ag_ui.core import RunAgentInput, UserMessage
from fastapi import APIRouter, Depends, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.conversation_agent_checks import request_authz_service
from app.authz.org_context import OrgContext
from app.authz.policies import PRIVATE, authz_policy
from app.authz.service import AuthzService
from app.dependencies import (
    ChatSubmissionConversation,
    CurrentUser,
    get_current_user,
    get_db,
    get_org_context,
    verify_csrf,
)
from app.routers.conversation_gate_http import (
    AG_UI_SUBMIT,
    BoundedConversationJsonRoute,
    ConversationErrorResponse,
)
from app.services.ag_ui_control_commands import submit_control_command
from app.services.ag_ui_start_input import start_message_id
from app.services.ag_ui_submission import submit_ag_ui_run
from app.services.moldy_context import invalid_context, is_main_execution
from app.services.tool_connection_wait_open import connection_wait_requested
from app.services.tool_connection_waits import input_connection_wait

QUEUE_RECEIPT_MEDIA_TYPE = "application/vnd.moldy.run-receipt+json"

router = APIRouter(tags=["conversations"], route_class=BoundedConversationJsonRoute)


async def ag_ui_run_response(
    request: Request, context: OrgContext, conversation_id: UUID, public_run_id: str
) -> StreamingResponse:
    from app.services.ag_ui_read import ag_ui_run_response as read_run

    return await read_run(request, context, conversation_id, public_run_id)


def _receipt_headers(response: Response) -> dict[str, str]:
    """The run and input headers of the stream the JSON answer replaces."""
    return {
        name: value
        for name, value in response.headers.items()
        if name not in {"content-type", "x-accel-buffering", "x-stream-protocol"}
    }


@router.post(
    AG_UI_SUBMIT,
    response_class=StreamingResponse,
    responses={
        200: {
            "content": {
                "text/event-stream": {"schema": {"type": "string"}},
                QUEUE_RECEIPT_MEDIA_TYPE: {"schema": {"type": "object"}},
            }
        },
        413: {"model": ConversationErrorResponse, "description": "Request body limit exceeded"},
        422: {"model": ConversationErrorResponse, "description": "Invalid input or policy refusal"},
        503: {"model": ConversationErrorResponse, "description": "Required check incomplete"},
    },
)
@authz_policy(PRIVATE("conversations", param="conversation_id"))
async def post_ag_ui_run(
    conversation_id: UUID,
    run_input: RunAgentInput,
    request: Request,
    db: AsyncSession = Depends(get_db),
    user: CurrentUser = Depends(get_current_user),
    context: OrgContext = Depends(get_org_context),
    _csrf: None = Depends(verify_csrf),
    _authz: AuthzService = Depends(request_authz_service),
    *,
    conversation: ChatSubmissionConversation,
) -> Response:
    props = run_input.forwarded_props
    controls = props.get("moldy") if isinstance(props, dict) else None
    if (
        isinstance(controls, dict)
        and controls.get("operation") == "child_instruction"
        and await is_main_execution(db, context, conversation_id)
    ):
        raise invalid_context()
    control = await submit_control_command(db, conversation_id, context, run_input)
    if control is not None:
        return control
    from contextlib import nullcontext

    from app.conversation_gate.tool_tickets import HEADER, capture_turn

    if not run_input.resume and (zone := request.headers.get("X-Moldy-Timezone")) is not None:
        from fastapi import HTTPException

        from app.schemas.execution_timezone import TimezoneChoice

        try:
            db.info["browser_timezone"] = TimezoneChoice(timezone=zone).timezone
        except ValueError:
            raise HTTPException(422, "올바른 시간대를 선택해 주세요.") from None
    capture = request.headers.get(HEADER) == "1" and not run_input.resume
    with capture_turn(context, conversation_id) if capture else nullcontext([]) as issued:
        binding = await submit_ag_ui_run(
            db,
            request=request,
            context=context,
            user=user,
            conversation=conversation,
            run_input=run_input,
            wire_input=await request.json(),
        )
    response = await ag_ui_run_response(request, context, conversation_id, binding.public_run_id)
    if issued:
        response.headers[HEADER] = issued[0]
        response.headers["Cache-Control"] = "no-store"
    last = run_input.messages[-1] if run_input.messages else None
    props = run_input.forwarded_props
    controls = props.get("moldy") if isinstance(props, dict) else None
    operation = controls.get("operation", "send") if isinstance(controls, dict) else "send"
    if not run_input.resume and operation in ("send", "edit") and isinstance(last, UserMessage):
        response.headers["X-Moldy-Message-Id"] = (
            str(binding.input_id)
            if operation == "send" and binding.input_id is not None
            else start_message_id(
                conversation_id, run_input.run_id, last.id, protected=binding.protected_edit
            )
        )
    if connection_wait_requested(request) and binding.input_id is not None:
        wait = await input_connection_wait(db, context, conversation_id, binding.input_id)
        if wait is not None:
            return JSONResponse(
                {"inputId": str(binding.input_id), "connectionWait": wait},
                headers=_receipt_headers(response),
                media_type=QUEUE_RECEIPT_MEDIA_TYPE,
            )
    if request.headers.get("accept") == QUEUE_RECEIPT_MEDIA_TYPE and binding.input_id is not None:
        return JSONResponse(
            {"inputId": str(binding.input_id)},
            headers=_receipt_headers(response),
            media_type=QUEUE_RECEIPT_MEDIA_TYPE,
        )
    return response
