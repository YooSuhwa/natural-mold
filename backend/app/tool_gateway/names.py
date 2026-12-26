"""The name a model calls a tool by."""

from __future__ import annotations

import re
from collections.abc import Collection
from hashlib import sha256

CALL_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_-]{0,63}")


def with_key(name: str, kind: str, resource_key: str) -> str:
    """A name that only this tool can have. It never changes, because the key never does."""
    mark = sha256(resource_key.encode()).hexdigest()[:8]
    kept = re.sub(r"[^A-Za-z0-9_-]+", "_", name).strip("_-")
    if not kept or not kept[0].isalpha():
        kept = f"{kind}_{kept}" if kept else kind
    return f"{kept[:55].rstrip('_-')}_{mark}"


def call_name(name: str, kind: str, resource_key: str, taken: Collection[str]) -> str:
    """The tool's own name when it is valid and free, or one with its key."""
    if CALL_NAME.fullmatch(name) and name not in taken:
        return name
    return with_key(name, kind, resource_key)
