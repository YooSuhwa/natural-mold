"""Rank a tool catalog for a model that does not see all of it.

LangChain's own keyword retriever drops Hangul. This one reads Hangul as two-letter pieces and
ranks with both the model's query and the question the person asked.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from functools import lru_cache
from typing import Any

from langchain.agents.middleware import AgentMiddleware, ModelRequest
from langchain.agents.middleware.tool_search import SearchHit, ToolSearchMiddleware
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.tools import BaseTool

from app.chat_recovery.review_dispatch import settled_failure
from app.tool_gateway.catalog import ToolCatalog

type Catalog = Callable[[Mapping[str, Any], Any], Awaitable[Sequence[BaseTool]]]

SEARCH_TEXT = "search_text"
HOW_TO_SEARCH = (
    "Find a tool that is not in your list. Write the query in English: the service, the action "
    "and the object, in three to eight words."
)
_K1, _B = 1.2, 0.75
_LATIN = re.compile(r"[A-Z]+(?![a-z])|[A-Z]?[a-z]+|[0-9]+")
_HANGUL = re.compile(r"[가-힣]+")


def words(text: str) -> list[str]:
    found = [word.lower() for word in _LATIN.findall(text)]
    for run in _HANGUL.findall(text):
        found += [run[i : i + 2] for i in range(len(run) - 1)] or [run]
    return found


def _document(tool: BaseTool) -> str:
    known = tool.metadata or {}
    server = str(known.get("server_name") or "")
    korean = str(known.get(SEARCH_TEXT) or "")
    schema = tool.args_schema
    fields = (schema.get("properties") or ()) if isinstance(schema, dict) else tool.args
    return f"{server} {tool.name} {tool.description} {' '.join(fields)} {korean}"


class _Index:
    def __init__(self, documents: Sequence[str]) -> None:
        counts = [Counter(words(document)) for document in documents]
        lengths = [count.total() for count in counts]
        average = (sum(lengths) / len(lengths) if lengths else 0) or 1
        having = Counter(word for count in counts for word in count)
        self.postings: dict[str, list[tuple[int, float]]] = {}
        for at, count in enumerate(counts):
            norm = _K1 * (1 - _B + _B * lengths[at] / average)
            for word, times in count.items():
                rarity = math.log(1 + (len(counts) - having[word] + 0.5) / (having[word] + 0.5))
                self.postings.setdefault(word, []).append(
                    (at, rarity * times * (_K1 + 1) / (times + norm))
                )

    def scores(self, text: str) -> dict[int, float]:
        terms: dict[int, list[float]] = {}
        for word in set(words(text)):
            for at, score in self.postings.get(word, ()):
                terms.setdefault(at, []).append(score)
        return {at: math.fsum(scores) for at, scores in terms.items()}


@lru_cache(maxsize=64)
def _index(documents: tuple[str, ...]) -> _Index:
    return _Index(documents)


class KoreanToolRetriever:
    """The ``ToolRetriever`` of LangChain's ``ToolSearchMiddleware``."""

    def __init__(self, k: int = 5) -> None:
        self.k = k

    def retrieve(self, query: str, tools: Sequence[BaseTool], runtime: Any) -> list[SearchHit]:
        messages = runtime.state["messages"]
        asked = next((m.text for m in reversed(messages) if isinstance(m, HumanMessage)), "")
        scores = _index(tuple(map(_document, tools))).scores(f"{query} {asked}")
        exact = query.strip()
        for at, tool in enumerate(tools):
            if tool.name == exact:
                scores[at] = math.inf
        ranked = sorted(scores, key=lambda at: (-scores[at], tools[at].name))
        return [SearchHit(tools[at], scores[at]) for at in ranked[: self.k]]


class FoundToolMiddleware(AgentMiddleware):
    """Give the tool step a tool that only the catalog holds.

    LangChain records a found call under the tool's own name but leaves its tool step without the
    tool. The catalog is read again here, so a tool that was taken away after the search or during
    an approval cannot run.
    """

    def __init__(self, catalog: Catalog) -> None:
        super().__init__()
        self.catalog = catalog

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        if request.tool is None:
            for tool in await self.catalog(request.state, request.runtime):
                if tool.name == request.tool_call["name"]:
                    return await handler(request.override(tool=tool))
        return await handler(request)


class VisibleToolSearchMiddleware(ToolSearchMiddleware[Any, Any]):
    """Keep pinned and recent tools in the model's list, still within reach of ``call_tool``."""

    def prepare_request(
        self, request: ModelRequest[Any], catalog: Mapping[str, BaseTool]
    ) -> ModelRequest[Any]:
        hidden = ToolCatalog(tuple(catalog.values())).hidden(request.state)
        return super().prepare_request(request, {n: t for n, t in catalog.items() if n in hidden})

    async def awrap_tool_call(self, request: Any, handler: Callable[[Any], Awaitable[Any]]) -> Any:
        """A call that named no tool of the agent, or left out what it needs, sent nothing."""
        answer = await super().awrap_tool_call(request, handler)
        if (
            isinstance(answer, ToolMessage)
            and answer.status == "error"
            and any(tool.name == request.tool_call["name"] for tool in self.tools)
        ):
            return settled_failure(answer)
        return answer


def tool_search(catalog: Catalog, *, k: int = 5) -> list[AgentMiddleware[Any, Any, Any]]:
    """The two middlewares belong together, in this order."""
    return [
        FoundToolMiddleware(catalog),
        VisibleToolSearchMiddleware(
            retriever=KoreanToolRetriever(k),
            searchable_tools=catalog,
            loading="dispatch",
            search_tool_description=HOW_TO_SEARCH,
        ),
    ]
