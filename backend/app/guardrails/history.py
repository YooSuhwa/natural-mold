"""What a guardrail or a model provider refused stays out of later model input.

Stored messages keep what the user saw. Anything that feeds a model reads the history
through ``model_copy``: a refused value is replaced by a placeholder, and the notice the user
was shown is left out. Anything shown to someone else reads it through ``viewer_copy``, which
keeps the notices. The stored list is never changed.

A refusal is recorded on the message that answered it:

* ``BLOCKED_INPUTS`` on the notice: the user inputs refused before dispatch (stage ①).
* ``BLOCKED_SLOTS`` on the notice: the texts refused on the way to the model (stage ②).
* ``BLOCKED_ARGS`` on the refusing tool message: the argument leaves refused (stage ③).
* ``REFUSED_INPUTS`` on the notice: the user inputs of a request the model provider refused.
"""

from __future__ import annotations

import hashlib
from collections.abc import Collection, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, NamedTuple, cast

from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langgraph.config import get_config

from app.guardrails.public_sources import OMITTED, has_signed_link
from app.schemas.conversation_graph_input import (
    CHECKPOINT_BLOCK_MARKER,
    STEER_INPUT_MARKER,
    STEER_POSITION,
)

BLOCKED_INPUTS = "moldy_guardrail_blocked_inputs"
BLOCKED_SLOTS = "moldy_guardrail_blocked_slots"
BLOCKED_RESULT = "moldy_guardrail_blocked_result"
BLOCKED_ARGS = "moldy_guardrail_blocked_args"
REFUSED_INPUTS = "moldy_model_refused_inputs"
BLOCKED_INPUT_TEXT = "[가드레일 입력 정책에 따라 제외됨]"
REFUSED_INPUT_TEXT = "[모델의 안전 정책으로 제외된 요청]"
PLACEHOLDER = "[가드레일 정책에 따라 제외됨]"
THINKING_BLOCKS = frozenset({"thinking", "redacted_thinking", "reasoning"})


class RefusedTurnInputs(list[str]):
    """Run-local origin previews and IDs of refused supplements. Never save this object."""

    def __init__(self) -> None:
        super().__init__()
        self.steer_message_ids: set[str] = set()


_refused_input: ContextVar[RefusedTurnInputs | None] = ContextVar(
    "moldy_refused_input", default=None
)


@contextmanager
def watch_refused_input() -> Iterator[RefusedTurnInputs]:
    """Collect whether the run's own request was refused; non-empty when it was."""
    seen = RefusedTurnInputs()
    token = _refused_input.set(seen)
    try:
        yield seen
    finally:
        _refused_input.reset(token)


def note_refused_input(
    messages: Sequence[BaseMessage], *, denied_ids: Collection[str | int] | None = None
) -> None:
    """Tell the watching run that its request was refused (the root agent only).

    A subagent's "request" is its parent's delegation, not what the user wrote.
    """
    seen = _refused_input.get()
    if seen is None:
        return
    try:
        namespace = get_config().get("configurable", {}).get("checkpoint_ns")
    except RuntimeError:
        return
    if isinstance(namespace, str) and "|" not in namespace:
        inputs = current_inputs(messages)
        for offset, (_, human) in enumerate(inputs):
            if denied_ids is not None and (human.id or offset) not in denied_ids:
                continue
            if human.response_metadata.get(STEER_INPUT_MARKER) is True:
                if human.id is not None:
                    seen.steer_message_ids.add(human.id)
            else:
                seen.append(str(human.text)[:500])


class Slot(NamedTuple):
    message: int
    kind: str
    key: tuple[Any, ...]


def leaves(value: Any, path: tuple[Any, ...] = ()) -> list[tuple[tuple[Any, ...], str]]:
    if isinstance(value, str):
        return [(path, value)]
    if isinstance(value, dict):
        return [leaf for k, v in value.items() for leaf in leaves(v, (*path, k))]
    if isinstance(value, list | tuple):
        return [leaf for i, v in enumerate(value) for leaf in leaves(v, (*path, i))]
    return []


def replace_leaf(value: Any, path: tuple[Any, ...], text: str) -> Any:
    if not path:
        return text
    head, rest = path[0], path[1:]
    if isinstance(value, dict):
        return {**value, head: replace_leaf(value[head], rest, text)}
    items = list(value)
    items[head] = replace_leaf(items[head], rest, text)
    return items if isinstance(value, list) else tuple(items)


def message_texts(index: int, message: BaseMessage) -> list[tuple[Slot, str]]:
    found: list[tuple[Slot, str]] = []
    content = message.content
    if isinstance(content, str):
        found.append((Slot(index, "content", ()), content))
    elif isinstance(content, list):
        for i, block in enumerate(content):
            if isinstance(block, str):
                found.append((Slot(index, "block", (i,)), block))
            elif isinstance(block, dict) and block.get("type") not in THINKING_BLOCKS:
                if isinstance(block.get("text"), str):
                    found.append((Slot(index, "block", (i, "text")), block["text"]))
                if isinstance(block.get("input"), dict):
                    for path, text in leaves(block["input"]):
                        found.append((Slot(index, "block", (i, "input", *path)), text))
    if isinstance(message, AIMessage):
        for c, call in enumerate(message.tool_calls):
            for path, text in leaves(call.get("args")):
                found.append((Slot(index, "arg", (c, *path)), text))
    return found


def rebuild[M: BaseMessage](message: M, changes: dict[Slot, str]) -> M:
    update: dict[str, Any] = {}
    content = message.content
    for slot, text in changes.items():
        if slot.kind == "content":
            content = text
        elif slot.kind == "block":
            blocks = list(content) if isinstance(content, list) else []
            i, *path = slot.key
            blocks[i] = text if not path else replace_leaf(blocks[i], tuple(path), text)
            content = blocks
    if content is not message.content:
        update["content"] = content
    if isinstance(message, AIMessage):
        calls: list[Any] = list(message.tool_calls)
        for slot, text in changes.items():
            if slot.kind == "arg":
                c, *path = slot.key
                calls[c] = {**calls[c], "args": replace_leaf(calls[c]["args"], tuple(path), text)}
        if any(slot.kind == "arg" for slot in changes):
            update["tool_calls"] = calls
    return message.model_copy(update=update)


def current_inputs(
    messages: Sequence[BaseMessage], *, end: int | None = None
) -> list[tuple[int, HumanMessage]]:
    """The last ordinary user request and any steers at the same model boundary."""
    group: list[tuple[int, HumanMessage]] = []
    found_ordinary = False
    for index in reversed(range(len(messages) if end is None else end)):
        message = messages[index]
        if isinstance(message, HumanMessage):
            if message.response_metadata.get(STEER_INPUT_MARKER) is True:
                group.append((index, message))
            elif not found_ordinary:
                group.append((index, message))
                found_ordinary = True
        elif group:
            break
    return list(reversed(group))


def is_block_notice(message: BaseMessage) -> bool:
    """The answer shown instead of a model call that a guardrail refused."""
    if not isinstance(message, AIMessage):
        return False
    meta = message.response_metadata
    return any(
        isinstance(meta.get(key), list) for key in (BLOCKED_INPUTS, BLOCKED_SLOTS, REFUSED_INPUTS)
    )


def refused_answers(messages: Sequence[BaseMessage]) -> set[str | None]:
    """The answers of the turns that the model provider refused in the end."""
    refused: set[str | None] = set()
    turn: list[str | None] = []
    for message in messages:
        if isinstance(message.response_metadata.get(REFUSED_INPUTS), list):
            refused.update(turn)
        elif isinstance(message, AIMessage):
            turn.append(message.id)
        elif isinstance(message, HumanMessage) and not message.response_metadata.get(
            STEER_INPUT_MARKER
        ):
            turn = []
    return refused


def has_refusal_record(message: BaseMessage) -> bool:
    if isinstance(message, ToolMessage):
        return message.response_metadata.get(BLOCKED_RESULT) is True or isinstance(
            message.response_metadata.get(BLOCKED_ARGS), list
        )
    return is_block_notice(message)


def text_digest(text: str) -> str:
    """Identifies a refused text without keeping it."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def _argument_slots(
    index: int, message: AIMessage, paths: dict[str, list[tuple[Any, ...]]]
) -> set[Slot]:
    """Where the refused argument leaves of ``message``'s tool calls sit in the message."""
    found: set[Slot] = set()
    for c, call in enumerate(message.tool_calls):
        for path in paths.get(call.get("id") or "", []):
            found.add(Slot(index, "arg", (c, *path)))
    if isinstance(message.content, list):
        for i, block in enumerate(message.content):
            if isinstance(block, dict):
                for path in paths.get(block.get("id") or "", []):
                    found.add(Slot(index, "block", (i, "input", *path)))
    return found


def without_streamed_arguments(message: AIMessage, call_ids: set[str]) -> AIMessage:
    """Drop the raw streamed JSON of a refused call; the parsed arguments carry the rest."""
    raw_calls = message.additional_kwargs.get("tool_calls")
    if isinstance(raw_calls, list) and any(
        isinstance(call, dict) and call.get("id") in call_ids for call in raw_calls
    ):
        message = message.model_copy(
            update={
                "additional_kwargs": {
                    key: value
                    for key, value in message.additional_kwargs.items()
                    if key != "tool_calls"
                }
            }
        )
    if not isinstance(message.content, list):
        return message
    blocks = [
        {**block, "partial_json": ""}
        if isinstance(block, dict) and block.get("id") in call_ids and block.get("partial_json")
        else block
        for block in message.content
    ]
    if all(new is old for new, old in zip(blocks, message.content, strict=True)):
        return message
    return message.model_copy(update={"content": blocks})


def model_copy(
    messages: Sequence[BaseMessage],
    *,
    branch_records: Sequence[BaseMessage] = (),
    aligned: bool = False,
) -> list[BaseMessage]:
    """Model-visible history. Summarizers need a placeholder at each notice's index."""
    readable = viewer_copy(messages, branch_records=branch_records)
    if aligned:
        return [
            m.model_copy(update={"content": PLACEHOLDER}) if is_block_notice(m) else m
            for m in readable
        ]
    return [m for m in readable if not is_block_notice(m)]


def viewer_copy(
    messages: Sequence[BaseMessage], *, branch_records: Sequence[BaseMessage] = ()
) -> list[BaseMessage]:
    """``messages`` for someone other than the author: refused values replaced.

    Same length and order as ``messages``; the notices stay, so the reader sees that a turn
    was refused without seeing what it carried.
    """
    denied_humans: dict[str, str] = {}
    denied_slots: dict[str, list[dict[str, Any]]] = {}
    denied_args: dict[str, list[tuple[Any, ...]]] = {}
    denied_results = {
        m.tool_call_id
        for m in branch_records
        if isinstance(m, ToolMessage) and m.response_metadata.get(BLOCKED_RESULT) is True
    }
    safe: list[BaseMessage] = list(messages)

    for index, message in enumerate((*messages, *branch_records)):
        if isinstance(message, ToolMessage):
            paths = message.response_metadata.get(BLOCKED_ARGS)
            if isinstance(paths, list):
                denied_args.setdefault(message.tool_call_id, []).extend(tuple(p) for p in paths)
        if not is_block_notice(message):
            continue
        for key, text in (
            (BLOCKED_INPUTS, BLOCKED_INPUT_TEXT),
            (REFUSED_INPUTS, REFUSED_INPUT_TEXT),
        ):
            refs = message.response_metadata.get(key)
            if not isinstance(refs, list):
                continue
            denied_humans.update((ref, text) for ref in refs if isinstance(ref, str))
            offsets = {ref for ref in refs if type(ref) is int}
            if offsets and index < len(messages):
                for offset, (pos, human) in enumerate(current_inputs(messages, end=index)):
                    if offset in offsets:
                        safe[pos] = HumanMessage(content=text, id=human.id)
        for ref in message.response_metadata.get(BLOCKED_SLOTS) or []:
            if isinstance(ref, dict) and isinstance(ref.get("id"), str):
                denied_slots.setdefault(ref["id"], []).append(ref)

    for index, message in enumerate(messages):
        refs = denied_slots.get(message.id or "", [])
        if isinstance(message, HumanMessage):
            if message.id in denied_humans:
                safe[index] = HumanMessage(content=denied_humans[message.id], id=message.id)
            elif message.response_metadata.get(CHECKPOINT_BLOCK_MARKER):
                safe[index] = HumanMessage(
                    content=BLOCKED_INPUT_TEXT,
                    id=message.id,
                    response_metadata={
                        key: value
                        for key, value in message.response_metadata.items()
                        if key in (CHECKPOINT_BLOCK_MARKER, STEER_INPUT_MARKER, STEER_POSITION)
                    },
                )
            elif refs:
                safe[index] = HumanMessage(content=PLACEHOLDER, id=message.id)
            continue
        if isinstance(message, ToolMessage) and (
            (
                message.tool_call_id in denied_results
                and not message.response_metadata.get(BLOCKED_RESULT)
            )
            or has_signed_link(message.artifact)
            or (
                not (
                    message.name == "read_file"
                    and isinstance(message.content, str)
                    and message.artifact is None
                )
                and has_signed_link(message.content)
            )
        ):
            safe[index] = ToolMessage(
                content=PLACEHOLDER if message.tool_call_id in denied_results else OMITTED,
                id=message.id,
                tool_call_id=message.tool_call_id,
                name=message.name,
            )
            continue
        if not refs and not (denied_args and isinstance(message, AIMessage)):
            continue
        digests = {ref.get("digest") for ref in refs}
        places = {(str(ref.get("kind")), tuple(ref.get("key") or ())) for ref in refs}
        wanted = (
            _argument_slots(index, message, denied_args)
            if denied_args and isinstance(message, AIMessage)
            else set()
        )
        slots = [
            slot
            for slot, text in message_texts(index, message)
            if slot in wanted
            or text_digest(text) in digests
            or (None in digests and (slot.kind, slot.key) in places)
        ]
        if slots:
            safe[index] = rebuild(message, dict.fromkeys(slots, PLACEHOLDER))
        if isinstance(message, AIMessage):
            refused_calls = set(denied_args)
            for slot in slots:
                if slot.kind == "arg":
                    call_id = message.tool_calls[slot.key[0]].get("id")
                elif slot.kind == "block" and isinstance(message.content, list):
                    block = message.content[slot.key[0]]
                    call_id = block.get("id") if isinstance(block, dict) else None
                else:
                    continue
                if isinstance(call_id, str):
                    refused_calls.add(call_id)
            if refused_calls:
                safe[index] = without_streamed_arguments(
                    cast("AIMessage", safe[index]), refused_calls
                )
    return safe
