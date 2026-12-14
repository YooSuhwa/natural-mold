"""Bound pure string transformations to one snapshot, including cancellation."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from typing import Any

_cache: ContextVar[dict[tuple[Any, ...], Any] | None] = ContextVar("projection_memo", default=None)


@contextmanager
def projection_memo() -> Iterator[None]:
    entries: dict[tuple[Any, ...], Any] = {}
    token = _cache.set(entries)
    try:
        yield
    finally:
        entries.clear()
        _cache.reset(token)


def repeated_text[T](fn: Callable[[str], T]) -> Callable[[str], T]:
    @wraps(fn)
    def apply(value: str) -> T:
        cache = _cache.get()
        if cache is None or len(value) > 4096:
            return fn(value)
        key = (fn, value)
        if key in cache:
            return cache[key]
        result = fn(value)
        if len(cache) < 4096:
            cache[key] = result
        return result

    return apply
