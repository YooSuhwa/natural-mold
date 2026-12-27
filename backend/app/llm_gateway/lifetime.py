"""A run owns the gateway clients used by its graph, even when graph construction fails."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import UUID
from weakref import finalize

if TYPE_CHECKING:
    from langchain_core.language_models import BaseChatModel

    from app.agent_runtime.lease_model_factory import LeaseOwnedModel


@dataclass(slots=True)
class _Owner:
    stack: AsyncExitStack = field(default_factory=AsyncExitStack)
    active: bool = True
    run_id: UUID | None = None


_owner: ContextVar[_Owner | None] = ContextVar("gateway_model_owner", default=None)


@asynccontextmanager
async def model_lifetime() -> AsyncIterator[None]:
    owner = _Owner()
    async with owner.stack:
        token = _owner.set(owner)
        try:
            yield
        finally:
            owner.active = False
            _owner.reset(token)


def lifetime_active() -> bool:
    owner = _owner.get()
    return owner is not None and owner.active


def register_model(owned: LeaseOwnedModel) -> BaseChatModel:
    owner = _owner.get()
    if owner is None or not owner.active:
        from app.agent_runtime.lease_owned_model_client import close_unused_owned

        close_unused_owned(owned.aclose)
        raise RuntimeError("gateway model requires an active model_lifetime")
    owner.stack.push_async_callback(owned.aclose)
    return owned.model


def bind_model_run(run_id: UUID | None) -> None:
    owner = _owner.get()
    if owner and owner.active and run_id is not None:
        owner.run_id = run_id


def model_run_id() -> UUID | None:
    owner = _owner.get()
    return owner.run_id if owner and owner.active else None


def _close_unclaimed(models: list[LeaseOwnedModel]) -> None:
    if models:
        from app.agent_runtime.lease_owned_model_client import close_unused_owned

        for model in models:
            close_unused_owned(model.aclose)


class StagedModels:
    """Child agents are assembled before their parent starts or even has a run ID."""

    def __init__(self) -> None:
        self._pending: list[LeaseOwnedModel] = []
        self._cleanup = finalize(self, _close_unclaimed, self._pending)
        self._cleanup.atexit = False

    def add(self, owned: LeaseOwnedModel) -> BaseChatModel:
        self._pending.append(owned)
        return owned.model

    def claim(self) -> None:
        if lifetime_active():
            for owned in self._pending:
                register_model(owned)
            self._pending.clear()
