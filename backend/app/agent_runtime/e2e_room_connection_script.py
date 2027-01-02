"""Scripted provider for the isolated Room connection-wait journey."""

from collections.abc import Sequence

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from app.agent_runtime.runtime.connection_guard_items import DETAILS

ROOM_CONNECTION_MARKER = "E2E_ROOM_CONNECTION_WAIT"
ROOM_CONNECTION_QUERY = "Room reports"
ROOM_CONNECTION_HELD_MARKER = "rooms_s15_held_connection_note"
ROOM_CONNECTION_FINAL = "E2E room news count is 17."
ROOM_CONNECTION_HELD_FINAL = "E2E room news count is 17 with the held note."
ROOM_CONNECTION_SKIPPED_FINAL = "E2E room news was skipped."
ROOM_CONNECTION_SKIPPED_HELD_FINAL = "E2E room news was skipped with the held note."

_NEWS_TOOL = "naver_search_news"
_SKIPPED = f"[Connection Guard] naver_search_news: skipped: {DETAILS['skipped']}"
_UNAVAILABLE = "E2E room connection result unavailable."


def room_connection_message(
    messages: Sequence[BaseMessage], tools: Sequence[str], *, agent_selected: bool
) -> AIMessage:
    if not messages or _NEWS_TOOL not in tools:
        return AIMessage(content=_UNAVAILABLE)
    last = messages[-1]
    notes = [
        m for m in messages if isinstance(m, HumanMessage) and m.text == ROOM_CONNECTION_HELD_MARKER
    ]
    if notes:
        if len(notes) != 1 or notes[0] is not last or last.content != ROOM_CONNECTION_HELD_MARKER:
            return AIMessage(content=_UNAVAILABLE)
        messages = messages[:-1]
    if not messages:
        return AIMessage(content=_UNAVAILABLE)
    source = next((m for m in reversed(messages) if isinstance(m, HumanMessage)), None)
    if source is None or not (agent_selected or source.content == ROOM_CONNECTION_MARKER):
        return AIMessage(content=_UNAVAILABLE)
    if not notes and messages[-1] is source:
        turn = sum(isinstance(m, HumanMessage) for m in messages)
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "name": _NEWS_TOOL,
                    "id": f"call_room_news_{turn}",
                    "args": {"query": ROOM_CONNECTION_QUERY},
                }
            ],
        )
    if len(messages) < 3 or not isinstance(result := messages[-1], ToolMessage):
        return AIMessage(content=_UNAVAILABLE)
    prior = messages[-2]
    if (
        result.name != _NEWS_TOOL
        or not result.tool_call_id
        or result.artifact is not None
        or not isinstance(prior, AIMessage)
        or prior.content != ""
        or prior.invalid_tool_calls
        or len(prior.tool_calls) != 1
    ):
        return AIMessage(content=_UNAVAILABLE)
    call = prior.tool_calls[0]
    if (
        call["name"] != _NEWS_TOOL
        or call["args"] != {"query": ROOM_CONNECTION_QUERY}
        or call["id"] != result.tool_call_id
    ):
        return AIMessage(content=_UNAVAILABLE)
    if result.status == "success" and result.content == "17":
        return AIMessage(content=ROOM_CONNECTION_HELD_FINAL if notes else ROOM_CONNECTION_FINAL)
    if result.status == "error" and result.content == _SKIPPED:
        return AIMessage(
            content=ROOM_CONNECTION_SKIPPED_HELD_FINAL if notes else ROOM_CONNECTION_SKIPPED_FINAL
        )
    return AIMessage(content=_UNAVAILABLE)
