"""Prevent a suspended streaming worker from dispatching after its job lease expires."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, cast

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.runnables import RunnableConfig
from langchain_core.runnables.config import merge_configs


class _DispatchGuard(BaseCallbackHandler):
    run_inline = True
    raise_error = True

    def __init__(self, owns_lease: Callable[[], bool]) -> None:
        self._owns_lease = owns_lease

    def _check(self, *_args: Any, **_kwargs: Any) -> None:
        if not self._owns_lease():
            raise asyncio.CancelledError

    on_chat_model_start = _check
    on_llm_start = _check
    on_tool_start = _check


_guard: ContextVar[_DispatchGuard | None] = ContextVar("stream_dispatch_guard", default=None)


@contextmanager
def guard_stream_dispatch(owns_lease: Callable[[], bool]) -> Iterator[None]:
    token = _guard.set(_DispatchGuard(owns_lease))
    try:
        yield
    finally:
        _guard.reset(token)


def guard_stream_config(config: dict[str, Any]) -> dict[str, Any]:
    guard = _guard.get()
    if guard is None:
        return config
    callbacks = merge_configs(
        cast(RunnableConfig, {"callbacks": config.get("callbacks")}), {"callbacks": [guard]}
    ).get("callbacks")
    return {**config, "callbacks": callbacks}
