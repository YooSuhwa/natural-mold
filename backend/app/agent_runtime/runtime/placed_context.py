"""Texts that ride the model request only, each in front of the question it was first sent with.

Recalled memories, the goal, a Room's instructions and the note of a regeneration are never
stored in the chat. Every request puts them back where they first stood, so it starts with the
bytes of the request before it.
"""

from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, ClassVar
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain_core.messages import AIMessage, AnyMessage, BaseMessage, HumanMessage

from app.agent_runtime.runtime.model_response_content import has_visible_ai_content
from app.schemas.conversation_graph_input import STEER_INPUT_MARKER

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class PlacedRecall:
    """What one turn recalled and the question it goes in front of."""

    question_id: str | None
    """``None`` for this run's recall until its first request shows which message it is."""
    day: str
    lines: tuple[tuple[UUID, str], ...]
    keep_question: Callable[[str], Awaitable[None]] | None = field(
        default=None, compare=False, repr=False
    )


def branch(request: ModelRequest) -> Sequence[AnyMessage]:
    """The whole branch, the messages that a summary replaced in the request included."""
    return (getattr(request, "state", None) or {}).get("messages") or request.messages


def _is_summary(message: BaseMessage) -> bool:
    return message.additional_kwargs.get("lc_source") == "summarization"


def _summaries(request: ModelRequest) -> int:
    """How many messages at the start stand for the turns that were left out. The main chat
    does not mark its one: it is an answer that the branch does not have."""
    stored = {message.id for message in branch(request)}
    told = (
        at
        for at, message in enumerate(request.messages)
        if not _is_summary(message) and (message.id in stored or not isinstance(message, AIMessage))
    )
    return next(told, len(request.messages))


def without_placed(request: ModelRequest) -> list[AnyMessage]:
    """The messages of ``request`` that the chat keeps, and its summary."""
    kept = {message.id for message in branch(request)}
    return [
        message
        for message in request.messages
        if not isinstance(message, HumanMessage) or message.id in kept or _is_summary(message)
    ]


def current_question(request: ModelRequest) -> str | None:
    return latest_question(branch(request))


def _is_question(message: BaseMessage) -> bool:
    """What a person adds while a run works is not a new question."""
    return (
        isinstance(message, HumanMessage)
        and not message.response_metadata.get(STEER_INPUT_MARKER)
        and not _is_summary(message)
    )


def latest_question(messages: Sequence[BaseMessage]) -> str | None:
    return next((m.id for m in reversed(messages) if m.id and _is_question(m)), None)


def has_answer(messages: Sequence[BaseMessage]) -> bool:
    """Whether the last question has an answer, so that only what was added to it waits for one."""
    for message in reversed(messages):
        if (
            isinstance(message, AIMessage)
            and not message.tool_calls
            and has_visible_ai_content(message)
        ):
            return True
        if _is_question(message):
            return False
    return False


def still_told[T](
    request: ModelRequest, placed: Iterable[tuple[str | None, T]]
) -> list[tuple[str | None, T]]:
    """``placed`` of this branch, in its order. Of the ones whose question or answer a summary
    replaced only the last is left, and its id is ``None``. A question that was withdrawn takes
    its text along."""
    order: dict[str | None, int] = {None: -1}
    order |= {message.id: at for at, message in enumerate(branch(request)) if message.id}
    sent = {message.id for message in request.messages if message.id}
    summed_up = _summaries(request) > 0
    first = min((order[ident] for ident in sent if ident in order), default=len(order))
    mine = sorted((item for item in placed if item[0] in order), key=lambda item: order[item[0]])
    replaced = [
        value
        for question, value in mine
        if question is None or (question not in sent and summed_up and order[question] < first)
    ]
    return [
        *((None, value) for value in replaced[-1:]),
        *((question, value) for question, value in mine if question in sent),
    ]


def in_front[T: AnyMessage](
    messages: Iterable[T], placed: Mapping[str | None, Sequence[T]]
) -> list[T]:
    """``messages`` with the ``placed`` ones each in front of the message of that id."""
    return [item for message in messages for item in (*placed.get(message.id, ()), message)]


def put_in(
    request: ModelRequest, placed: Iterable[tuple[str | None, Sequence[AnyMessage]]]
) -> ModelRequest:
    """Each in front of the message of its id; the ones of ``None`` right after the summary."""
    at = dict(placed)
    after_summary = at.pop(None, [])
    start = _summaries(request)
    head, tail = request.messages[:start], request.messages[start:]
    return request.override(messages=[*head, *after_summary, *in_front(tail, at)])


def put_back(
    request: ModelRequest, texts: Iterable[tuple[str | None, str]], name: str
) -> ModelRequest:
    return put_in(
        request, ((ident, [HumanMessage(content=text, name=name)]) for ident, text in texts)
    )


class RootContextMiddleware(AgentMiddleware):
    """``placed`` texts in front of the questions they were first sent with, and ``block`` in
    front of this run's question unless it is what this branch was told last."""

    message_name: ClassVar[str]

    def __init__(
        self,
        block: str | None,
        placed: Iterable[tuple[str | None, str]] = (),
        keep_question: Callable[[str], Awaitable[None]] | None = None,
    ) -> None:
        super().__init__()
        self.block = block
        self._placed = list(placed)
        self._keep_question = keep_question

    def _pin(self, request: ModelRequest) -> str | None:
        """The question that ``block`` is sent with now for the first time."""
        told = [text for _, text in still_told(request, self._placed)]
        if not self.block or told[-1:] == [self.block]:
            return None
        question = current_question(request)
        self._placed.append((question, self.block))
        return question

    def _request(self, request: ModelRequest) -> ModelRequest:
        return put_back(request, still_told(request, self._placed), self.message_name)

    def wrap_model_call(self, request: ModelRequest, handler: Callable[[ModelRequest], Any]) -> Any:
        self._pin(request)
        return handler(self._request(request))

    async def awrap_model_call(
        self, request: ModelRequest, handler: Callable[[ModelRequest], Awaitable[Any]]
    ) -> Any:
        question = self._pin(request)
        if question and self._keep_question is not None:
            try:
                await self._keep_question(question)
            except Exception as exc:
                logger.warning("%s was not kept: %s", self.message_name, type(exc).__name__)
        return await handler(self._request(request))


__all__ = [
    "PlacedRecall",
    "RootContextMiddleware",
    "branch",
    "current_question",
    "has_answer",
    "in_front",
    "latest_question",
    "put_back",
    "put_in",
    "still_told",
    "without_placed",
]
