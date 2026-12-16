"""Personal Compose settings shared atomically by the API, worker and provider.

Only the API can write this volume. Never put a credential, conversation ID or
Docker socket in it. The provider publishes telemetry on the separate pin volume.
"""

from __future__ import annotations

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal, Self
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, model_validator

from app.cancel_deferred import finish_then_cancel
from app.config import settings

CONTROL = Path("/run/moldy-control")
IDENTITY = Path("/run/moldy-sandbox")
Action = Literal["save", "reset", "clear"]


class SandboxPolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)
    enabled: bool
    reuse: bool
    warm: bool
    max_count: int = Field(ge=0, le=128)
    reserve: int = Field(ge=1, le=8)
    warm_idle: int = Field(ge=5, le=86400)
    idle: int = Field(ge=15, le=3480)
    retention: int = Field(ge=60, le=3480)

    @model_validator(mode="after")
    def ordered(self) -> Self:
        if self.idle > self.retention:
            raise ValueError("Idle time cannot exceed retention")
        return self

    @property
    def target(self) -> int:
        if not (self.enabled and self.reuse and self.warm):
            return 0
        return min(self.reserve, self.max_count - 1) if self.max_count else self.reserve


class SandboxUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    revision: int = Field(ge=0)
    action: Action
    policy: SandboxPolicy | None = None

    @model_validator(mode="after")
    def valid_update(self) -> Self:
        if (self.action == "save") != (self.policy is not None):
            raise ValueError("Only save accepts a policy")
        return self


class SandboxChange(BaseModel):
    at: datetime
    action: Action
    fields: list[str]


class Document(BaseModel):
    revision: int = 0
    policy: SandboxPolicy | None = None
    # Older installations used a counter. New clears use unique generations
    # so an acknowledgement from another installation cannot resume this one.
    cleared: int = 0
    history: list[SandboxChange] = Field(default_factory=list)


def available() -> bool:
    return settings.personal_docker and CONTROL.is_dir() and (IDENTITY / "default-limit").is_file()


def defaults() -> SandboxPolicy:
    try:
        limit = int((IDENTITY / "default-limit").read_text())
    except FileNotFoundError:
        limit = 8
    retention = min(settings.goal_sandbox_retention_seconds, 3480)
    return SandboxPolicy(
        enabled=settings.skill_sandbox_enabled,
        reuse=settings.goal_sandbox_enabled,
        warm=settings.goal_sandbox_warm_pool_enabled,
        max_count=min(limit, 128),
        reserve=1,
        warm_idle=min(settings.goal_sandbox_warm_pool_idle_seconds, 86400),
        idle=min(settings.goal_sandbox_idle_seconds, retention),
        retention=retention,
    )


def read() -> Document:
    try:
        return Document.model_validate_json((CONTROL / "settings.json").read_bytes())
    except FileNotFoundError:
        return Document()


def effective(document: Document) -> SandboxPolicy:
    current = document.policy or defaults()
    return current.model_copy(
        update={
            "enabled": current.enabled and settings.skill_sandbox_enabled,
            "reuse": current.reuse and settings.goal_sandbox_enabled,
            "warm": current.warm and settings.goal_sandbox_warm_pool_enabled,
        }
    )


def override() -> SandboxPolicy | None:
    if not settings.personal_docker:
        return None
    try:
        return read().policy
    except (OSError, ValueError):
        # Broken state must not silently re-enable sandbox execution.
        return SandboxPolicy(
            enabled=False,
            reuse=False,
            warm=False,
            max_count=1,
            reserve=1,
            warm_idle=600,
            idle=600,
            retention=1800,
        )


class Conflict(Exception):
    pass


def _write_pending(temp: Path, doc: Document) -> None:
    with temp.open("w") as file:
        file.write(doc.model_dump_json())
        file.flush()
        os.fsync(file.fileno())


@asynccontextmanager
async def stage(update: SandboxUpdate) -> AsyncIterator[Document]:
    """Serialize writers through audit commit. Readers see only published settings."""

    import fcntl

    with (CONTROL / "lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                # Another request can be awaiting a DB commit on this event loop.
                await asyncio.sleep(0.025)
        doc = read()
        if doc.revision != update.revision:
            raise Conflict
        before = effective(doc).model_dump()
        doc.revision += 1
        if update.action == "clear":
            doc.cleared = uuid4().int
        else:
            doc.policy = update.policy
        after = effective(doc).model_dump()
        if update.policy and update.policy.model_dump() != after:
            raise ValueError("Disabled by deployment")
        change = SandboxChange(
            at=datetime.now(UTC),
            action=update.action,
            fields=[key for key in after if before[key] != after[key]],
        )
        doc.history = [change, *doc.history[:19]]
        temp = CONTROL / "settings.tmp"
        try:
            await finish_then_cancel(asyncio.to_thread(_write_pending, temp, doc))
            yield doc
            temp.replace(CONTROL / "settings.json")
        finally:
            temp.unlink(missing_ok=True)


def reuse_permitted() -> bool:
    policy = override()
    return policy is None or (policy.enabled and policy.reuse)
