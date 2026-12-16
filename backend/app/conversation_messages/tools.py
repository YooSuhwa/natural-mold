"""The tool a root chat agent gets for sending a request to another conversation.

Who is asking comes from the run, never from the model's arguments.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Annotated, Any, Final

from langchain_core.tools import BaseTool, InjectedToolCallId
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.conversation_messages import ConversationMessageTool, service
from app.conversation_messages.service import SendRefused, SendScope
from app.database import async_session, tenant_session
from app.services.tool_connection_wait_queue import is_held
from app.tools.risk import RISK_METADATA_KEY, ToolRiskLevel, risk_metadata_dict

SEND_TO_CONVERSATION: Final = "send_to_conversation"
_DESCRIPTION: Final = (
    "Send a request to another conversation the user has with you, so that the work "
    "happens there. Use it when the user asks you to pass something on to an earlier "
    "conversation; find its id with search_conversations first. The other conversation "
    "does not see this one: put everything it needs in the message. The request is not "
    "the user's approval of anything there. With expect_reply, its answer is sent back to "
    "you once when it finishes; do not send another request in response to that answer."
)

SessionFactory = Callable[[], AsyncSession]


class _Send(BaseModel):
    conversation_id: str = Field(description="An id returned by search_conversations.")
    message: str = Field(
        min_length=1,
        max_length=8000,
        description="What the other conversation should do, with everything it needs.",
    )
    expect_reply: bool = Field(
        default=True, description="Send the other conversation's answer back when it finishes."
    )
    tool_call_id: Annotated[str, InjectedToolCallId]


def build_send_tool(scope: SendScope, *, session_factory: SessionFactory | None = None) -> BaseTool:
    async def send_to_conversation(
        conversation_id: str, message: str, tool_call_id: str, expect_reply: bool = True
    ) -> str:
        try:
            target = uuid.UUID(str(conversation_id).strip())
        except ValueError:
            return "That is not a conversation id. Use search_conversations to find it."
        try:
            async with tenant_session(scope.context, maker=session_factory or async_session) as db:
                receipt, title = await service.send(
                    db, scope, target, message, expect_reply=expect_reply, tool_call_id=tool_call_id
                )
                placement = receipt.placement
                if placement == "next_run" and await is_held(db, receipt.queued.id):
                    placement = "connection"
                await db.commit()
        except SendRefused as refused:
            return str(refused)
        except ValueError:
            return "The message could not be sent as written. Send plain text."
        await service.after_send(target, receipt)
        when = {
            "next_run": "It starts working on it now.",
            "connection": (
                "It is waiting for a tool connection there and takes the request after that."
            ),
            "running": "It is working and takes the request at its next step.",
            "held": "It is waiting for the user's approval and takes the request after that.",
        }[placement]
        back = (
            " Its answer is sent back to you when it finishes."
            if expect_reply
            else " No answer is sent back."
        )
        return f'Sent to "{title}". {when}{back}'

    return ConversationMessageTool.from_function(
        coroutine=send_to_conversation,
        name=SEND_TO_CONVERSATION,
        description=_DESCRIPTION,
        args_schema=_Send,
        metadata={RISK_METADATA_KEY: risk_metadata_dict(ToolRiskLevel.WRITE_INTERNAL)},
    )


def send_tools_for_run(cfg: Any, run_id: str | None) -> list[BaseTool]:
    """The tool for a root chat run whose configuration allows it (``AgentConfig``)."""
    try:
        agent_id, conversation_id, run = (
            uuid.UUID(str(cfg.agent_id)),
            uuid.UUID(str(cfg.thread_id)),
            uuid.UUID(str(run_id)),
        )
    except ValueError:
        return []
    if not cfg.conversation_messages or cfg.run_path != "chat":
        return []
    return [build_send_tool(SendScope(cfg.org_context, agent_id, conversation_id, run))]
