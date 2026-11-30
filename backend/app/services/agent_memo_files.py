"""On-disk shared memo ``<data_root>/agents/<id>/AGENTS.md`` (plan 11.8; F-09).

Writes are staged: the new text goes to a temp file, the caller commits its database
changes, and only then is the temp file moved over the memo. A failed commit discards
the temp file and leaves the memo untouched. One host-level lock per memo serializes
read-modify-write (approve appends).
"""

from __future__ import annotations

import asyncio
import fcntl
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from app.agent_runtime.runtime_config import runtime_data_dir
from app.services.cancel_deferred import finish_then_cancel


def memo_path(agent_id: uuid.UUID) -> Path:
    return runtime_data_dir() / "agents" / str(agent_id) / "AGENTS.md"


def read_memo(agent_id: uuid.UUID) -> str:
    return _read_text(memo_path(agent_id))


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        # An editor may have cleared the memo while this request was reading it.
        return ""


@asynccontextmanager
async def _locked(agent_id: uuid.UUID) -> AsyncIterator[Path]:
    path = memo_path(agent_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_name(".AGENTS.md.lock").open("a") as lock:
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                await asyncio.sleep(0.02)
        try:
            yield path
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


async def commit_then_write(
    agent_id: uuid.UUID,
    render: Callable[[str], str],
    commit: Callable[[], Awaitable[None]],
) -> str:
    """Under the memo lock: ``render(current)`` → temp file → ``commit()`` → replace."""
    async with _locked(agent_id) as path:
        current = _read_text(path)
        content = render(current)
        tmp = path.with_name(f".AGENTS.md.{uuid.uuid4().hex}.tmp") if content else None
        if tmp is not None:
            tmp.write_text(content, encoding="utf-8")

        async def publish() -> None:
            await commit()
            if tmp is None:
                path.unlink(missing_ok=True)
            else:
                tmp.replace(path)

        try:
            # Keep the memo locked through publication if a client disconnects
            # while the database commit is in flight.
            await finish_then_cancel(publish())
        finally:
            if tmp is not None:
                tmp.unlink(missing_ok=True)
        return content
