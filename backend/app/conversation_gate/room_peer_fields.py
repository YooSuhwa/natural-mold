"""Validate the provider-facing fields of a Room peer question and reply."""

import re
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.room_question_fields import (
    checked_room_question_call,
    parse_room_question_args,
)

ROOM_PEER_TOOL = "ask_room_agent"


def canonical_peer_id(value: object) -> UUID:
    if isinstance(value, str):
        try:
            identifier = UUID(value)
        except ValueError:
            pass
        else:
            if str(identifier) == value:
                return identifier
    raise GateRejected(GateReason.UNSUPPORTED_FIELD)


def peer_arguments(args: object) -> tuple[UUID, str]:
    if not isinstance(args, dict) or args.keys() != {"target_id", "question"}:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    question = parse_room_question_args({"question": args["question"]})["question"]
    return canonical_peer_id(args["target_id"]), question


async def checked_peer_call(
    policy: GatePolicy, raw: Mapping[str, Any], *, direction: Direction
) -> dict[str, Any]:
    if raw.get("name") != ROOM_PEER_TOOL:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    target, question = peer_arguments(raw.get("args"))
    checked = await checked_room_question_call(
        policy, {**raw, "name": "ask_user", "args": {"question": question}}, direction=direction
    )
    if checked["args"]["question"] != question:
        raise GateRejected(GateReason.POLICY_BLOCKED)
    return {
        **checked,
        "name": ROOM_PEER_TOOL,
        "args": {"target_id": str(target), "question": question},
    }


def peer_reply_pointer(value: object) -> tuple[UUID, str]:
    if (
        not isinstance(value, dict)
        or value.keys() != {"room_peer_reply", "digest"}
        or not isinstance(digest := value["digest"], str)
        or not re.fullmatch("[0-9a-f]{64}", digest)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return canonical_peer_id(value["room_peer_reply"]), digest
