from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from app.chat_recovery.receipts import ToolDispatch
from app.tools.search_errors import SearchPolicyError


@dataclass
class SearchDispatch:
    call: ToolDispatch
    started: bool = False
    rejected: bool = False


def local_search_rejection(error: Exception) -> None:
    from app.tools.definitions.search_transport import ResearchSearchError

    scope = current_search_dispatch()
    if scope and not scope.started and isinstance(error, (SearchPolicyError, ResearchSearchError)):
        scope.rejected = True


_call = ContextVar[SearchDispatch | None]("search_dispatch", default=None)


@contextmanager
def search_dispatch_scope(call: ToolDispatch) -> Iterator[SearchDispatch]:
    scope = SearchDispatch(call)
    token = _call.set(scope)
    try:
        yield scope
    finally:
        _call.reset(token)


def current_search_dispatch() -> SearchDispatch | None:
    return _call.get()
