"""Fail-closed bulk operations for one-way hashed offload storage."""

from __future__ import annotations

import re
from typing import Final

from deepagents.backends.protocol import (
    BackendProtocol,
    GlobResult,
    GrepMatch,
    GrepResult,
    LsResult,
)

BULK_ENUMERATION_DENIED: Final = "internal offload directories cannot be enumerated"
BULK_SEARCH_DENIED: Final = "internal offload directories cannot be searched"


class DenyHashedBulkOperationsMixin:
    """Deny operations that cannot project one-way physical tokens to logical paths."""

    domain: str
    _moldy_dirfd_safe = True

    def ls(self, path: str) -> LsResult:
        return LsResult(error=BULK_ENUMERATION_DENIED, entries=None)

    def glob(self, pattern: str, path: str | None = None) -> GlobResult:
        return GlobResult(error=BULK_ENUMERATION_DENIED, matches=None)

    def grep(
        self,
        pattern: str,
        path: str | None = None,
        glob: str | None = None,
        *,
        max_count: int | None = None,
        context_lines: int = 0,
    ) -> GrepResult:
        return GrepResult(error=BULK_SEARCH_DENIED, matches=None)


def search_one_result(
    backend: BackendProtocol,
    prefix: str,
    path: str,
    pattern: str,
    max_count: int | None,
) -> GrepResult:
    """Search only a known logical result through its normal, owner-scoped read operation."""
    if not path.startswith(prefix) or not re.fullmatch(
        r"[A-Za-z0-9_-][A-Za-z0-9_.-]{0,255}", path[len(prefix) :]
    ):
        return GrepResult(error=BULK_SEARCH_DENIED)
    if not pattern or len(pattern) > 2048 or (max_count is not None and max_count < 1):
        return GrepResult(error=BULK_SEARCH_DENIED)
    page = backend.read(path, limit=100_000)
    if page.error or not page.file_data or page.file_data.get("encoding") != "utf-8":
        return GrepResult(error=BULK_SEARCH_DENIED)
    limit = min(max_count or 100, 100)
    matches: list[GrepMatch] = []
    for line, text in enumerate(page.file_data["content"].splitlines(), 1):
        if pattern in text:
            if len(matches) == limit:
                return GrepResult(matches=matches, truncated=True)
            matches.append({"path": path, "line": line, "text": text})
    return GrepResult(matches=matches, truncated=page.next_offset is not None)
