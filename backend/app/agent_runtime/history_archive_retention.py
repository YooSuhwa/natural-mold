"""Storage deadlines fixed by the checkpoint that first produced an archive segment."""

from __future__ import annotations

import re
import time
from pathlib import Path

from langgraph.checkpoint.base.id import UUID

from app.agent_runtime.offload_storage_cleanup import remove_scoped_tree_with_status
from app.agent_runtime.offload_storage_fd import list_scoped_directories
from app.agent_runtime.offload_storage_types import PHYSICAL_ROOT

_TOKEN = re.compile(r"[0-9a-f]{32}\Z")
_DEADLINE = re.compile(r"[0-9]{1,12}\Z")


def archive_deadline(checkpoint_id: str, days: int) -> int:
    checkpoint = UUID(checkpoint_id)
    if checkpoint.version != 6 or not 1 <= days <= 3650:
        raise ValueError("invalid bounded archive checkpoint or retention period")
    # LangGraph v6 checkpoint time is measured in 100 ns intervals since October 1582.
    unix_seconds = (checkpoint.time - 0x01B21DD213814000) // 10_000_000
    return unix_seconds + days * 86_400


def archive_expired(deadline: int | None) -> bool:
    return deadline is not None and deadline <= time.time()


def purge_expired_archive_chunks(data_dir: Path, now: int) -> int:
    """Remove expired, deadline-isolated bytes. Keep link manifests and legacy files."""
    root = data_dir.resolve() / PHYSICAL_ROOT / "offload"

    def tokens(parts: tuple[str, ...]) -> tuple[str, ...]:
        return tuple(s for s in list_scoped_directories(root, parts) if _TOKEN.fullmatch(s))

    removed = 0
    for owner in tokens(("history",)):
        for conversation in tokens(("history", owner)):
            archives = ("history", owner, conversation, "archives-v1")
            for actor in tokens(archives):
                retained = (*archives, actor, "retained")
                for bucket in list_scoped_directories(root, retained):
                    if _DEADLINE.fullmatch(bucket) and int(bucket) <= now:
                        _, count = remove_scoped_tree_with_status(root, (*retained, bucket))
                        removed += count
    return removed
