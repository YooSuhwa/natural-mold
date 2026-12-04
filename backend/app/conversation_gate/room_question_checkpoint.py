"""The LangGraph writes needed to pause and resume one reviewed Room question."""

import re
from collections.abc import Mapping
from typing import Any

from langgraph.checkpoint.serde.types import INTERRUPT, RESUME, TASKS
from langgraph.types import Interrupt, Send

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.conversation_gate.room_question_fields import (
    MAX_QUESTION_CHARS,
    checked_room_question_call,
    checked_room_question_interrupt,
    room_question_runtime_enabled,
)
from app.conversation_gate.stream_text import checked_message_text

# The compiled tool node receives one Send for the one permitted call on the root graph.
QUESTION_TASK_PATH = "~__pregel_push, 0000000000, 0000000000"


def room_question_bound(graph: Any) -> bool:
    nodes = graph.nodes
    tools = (
        getattr(getattr(nodes.get("tools"), "bound", None), "tools_by_name", None)
        if isinstance(nodes, Mapping)
        else None
    )
    if not isinstance(tools, Mapping) or "ask_user" not in tools:
        return False
    from app.agent_runtime.tools.room_question import is_room_question_tool

    return is_room_question_tool(tools["ask_user"])


def _invalid() -> GateRejected:
    return GateRejected(GateReason.UNSUPPORTED_FIELD)


async def _send(policy: GatePolicy, value: Any) -> Send:
    if (
        type(value) is not Send
        or value.node != "tools"
        or value.timeout is not None
        or type(value.arg) is not list
        or len(value.arg) != 1
    ):
        raise _invalid()
    call = await checked_room_question_call(policy, value.arg[0], direction="egress")
    return Send("tools", [call])


async def checked_question_channel(policy: GatePolicy, key: str, value: Any) -> Any:
    if not room_question_runtime_enabled(policy):
        raise _invalid()
    if key == TASKS:
        # Pending writes carry a Send; the checkpoint carries a list of Sends.
        if type(value) is list and len(value) == 1:
            return [await _send(policy, value[0])]
        return await _send(policy, value)
    if key == INTERRUPT and type(value) in (list, tuple) and len(value) == 1:
        item = value[0]
        if (
            type(item) is not Interrupt
            or item.response_schema is not None
            or not isinstance(item.id, str)
            or not re.fullmatch(r"[0-9a-f]{32}", item.id)
        ):
            raise _invalid()
        question = await checked_room_question_interrupt(policy, item.value, direction="egress")
        return [Interrupt(value=question, id=item.id)]
    if key == RESUME and type(value) is list and len(value) == 1:
        response = value[0]
        if not isinstance(response, dict) or set(response) != {"decisions"}:
            raise _invalid()
        decisions = response["decisions"]
        if type(decisions) is not list or len(decisions) != 1:
            raise _invalid()
        answer = decisions[0]
        if (
            type(answer) is not dict
            or set(answer) != {"type", "message"}
            or answer["type"] != "respond"
            or not isinstance(answer["message"], str)
            or not answer["message"].strip()
            or len(answer["message"]) > MAX_QUESTION_CHARS
            or "\0" in answer["message"]
        ):
            raise _invalid()
        safe = await checked_message_text(policy, answer["message"], direction="ingress")
        return [{"decisions": [{"type": "respond", "message": safe}]}]
    raise _invalid()
