"""Validate and inspect the fields of an original requester's Room question."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any, Literal, NotRequired, TypedDict

from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text, is_private_egress_identifier
from app.conversation_gate.policy import Direction, GatePolicy
from app.conversation_gate.stream_text import checked_message_text

_CALL_ID = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.:-]{0,199}")
MAX_QUESTION_CHARS = 8000
MAX_OPTION_CHARS = 200
MAX_OPTIONS = 32


class RoomQuestionArgs(TypedDict):
    question: str
    options: NotRequired[list[str]]
    mode: NotRequired[Literal["multi_select"]]
    min_selections: NotRequired[int]
    max_selections: NotRequired[int]


class RoomQuestionValue(RoomQuestionArgs):
    type: str


def room_question_runtime_enabled(policy: GatePolicy | None) -> bool:
    return (
        policy is not None
        and policy.surface == "room_text"
        and policy.mode in ("off", "observe")
        and not policy.minimums
        and not policy.prohibit_original
        and policy.required_detector == "common"
    )


def _unsupported() -> GateRejected:
    return GateRejected(GateReason.UNSUPPORTED_FIELD)


def _field(value: object, limit: int) -> str:
    if not isinstance(value, str) or not value.strip() or "\x00" in value:
        raise _unsupported()
    if len(value) > limit:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    return value


def parse_room_question_args(args: object) -> RoomQuestionArgs:
    if not isinstance(args, Mapping) or set(args) - {
        "question",
        "options",
        "mode",
        "min_selections",
        "max_selections",
    }:
        raise _unsupported()
    fields: RoomQuestionArgs = {"question": _field(args.get("question"), MAX_QUESTION_CHARS)}
    if "options" in args:
        labels = args["options"]
        if not isinstance(labels, list) or len(labels) == 1:
            raise _unsupported()
        if len(labels) > MAX_OPTIONS:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        choices = [_field(label, MAX_OPTION_CHARS) for label in labels]
        if len({label.strip() for label in choices}) != len(choices):
            raise _unsupported()
        fields["options"] = choices
    if "mode" in args:
        count = len(fields.get("options", []))
        minimum = args.get("min_selections", 1)
        maximum = args.get("max_selections", count)
        if (
            args["mode"] != "multi_select"
            or count < 2
            or type(minimum) is not int
            or type(maximum) is not int
            or not 1 <= minimum <= maximum <= count
            or maximum < 2
        ):
            raise _unsupported()
        fields.update(mode="multi_select", min_selections=minimum, max_selections=maximum)
    elif "min_selections" in args or "max_selections" in args:
        raise _unsupported()
    return fields


def room_question_texts(args: object) -> list[str]:
    fields = parse_room_question_args(args)
    return [fields["question"], *fields.get("options", [])]


async def checked_room_question_args(
    policy: GatePolicy, args: object, *, direction: Direction
) -> RoomQuestionArgs:
    if not room_question_runtime_enabled(policy):
        raise _unsupported()
    fields = parse_room_question_args(args)

    async def checked(value: str, limit: int) -> str:
        safe = await checked_message_text(policy, value, direction=direction)
        if not safe.strip() or len(safe) > limit:
            raise GateRejected(GateReason.POLICY_BLOCKED)
        return safe

    result: RoomQuestionArgs = {
        **fields,
        "question": await checked(fields["question"], MAX_QUESTION_CHARS),
    }
    if "options" in fields:
        labels = [await checked(label, MAX_OPTION_CHARS) for label in fields["options"]]
        if len({label.strip() for label in labels}) != len(labels):
            raise GateRejected(GateReason.POLICY_BLOCKED)
        result["options"] = labels
    return result


async def checked_room_question_call(
    policy: GatePolicy, raw: object, *, direction: Direction
) -> dict[str, Any]:
    if (
        not isinstance(raw, Mapping)
        or raw.keys() - {"name", "args", "id", "type"}
        or raw.get("name") != "ask_user"
        or raw.get("type", "tool_call") != "tool_call"
    ):
        raise _unsupported()
    ident = raw.get("id")
    if not isinstance(ident, str) or not _CALL_ID.fullmatch(ident):
        raise _unsupported()
    if is_private_egress_identifier(ident):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    safe_id = await inspect_text(policy, ident, identifier="runtime", direction=direction)
    return {
        "name": "ask_user",
        "args": await checked_room_question_args(policy, raw.get("args"), direction=direction),
        "id": safe_id,
        "type": "tool_call",
    }


async def checked_room_question_interrupt(
    policy: GatePolicy, value: object, *, direction: Direction
) -> dict[str, Any]:
    if not isinstance(value, Mapping) or value.get("type") != "ask_user":
        raise _unsupported()
    args = await checked_room_question_args(
        policy, {k: v for k, v in value.items() if k != "type"}, direction=direction
    )
    return {"type": "ask_user", **args}
