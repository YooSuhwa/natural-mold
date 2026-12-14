"""Encrypted, host-local custody of measured calls before PostgreSQL accepts them.

A producer keeps an exclusive lock through staging or terminal ownership.
A process exit releases it. A recovery worker removes the record only after
the original tenant/event key has committed in the database.
"""

from __future__ import annotations

import asyncio
import fcntl
import hmac
import logging
import os
import stat
import tempfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import TYPE_CHECKING, BinaryIO
from uuid import UUID

from pydantic import TypeAdapter
from sqlalchemy.engine import make_url

from app.config import settings
from app.security import cipher, key_provider

if TYPE_CHECKING:
    from app.services.spend_writer import SpendEntry

logger = logging.getLogger(__name__)


@lru_cache(maxsize=1)
def _codec() -> TypeAdapter[SpendEntry]:
    from app.services.spend_writer import SpendEntry

    return TypeAdapter(SpendEntry)


def _keys() -> list[cipher.CipherKey]:
    url = make_url(settings.database_url)
    scope = f"moldy/spend/v1/{url.host}/{url.port}/{url.database}".encode()
    return [
        cipher.CipherKey.from_hex(hmac.digest(key.raw, scope, "sha256").hex())
        for key in key_provider.get_keys()
    ]


@dataclass
class Ticket:
    path: Path
    file: BinaryIO

    def acknowledge(self) -> None:
        # A crash before unlink only causes an idempotent replay.
        self.path.unlink(missing_ok=True)


def _sync_directory(root: Path) -> None:
    fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _directory(root: Path) -> None:
    if not root.exists():
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
        _sync_directory(root.parent.resolve())
    info = root.lstat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
        raise PermissionError("spend journal must be a private, owned directory")


def save(root: Path, entry: SpendEntry) -> Ticket:
    _directory(root)
    data = cipher.encrypt(_codec().dump_json(entry).decode(), _keys()[0]).encode("ascii")
    fd, name = tempfile.mkstemp(dir=root, prefix="charge-", suffix=".writing")
    handle = os.fdopen(fd, "wb")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        handle.write(data)
        handle.flush()
        # A complete, locked .writing file can still be authenticated and
        # replayed. A failed sync/rename must not discard the last readable copy.
        path = Path(name)
        try:
            os.fsync(fd)
            path = path.replace(path.with_suffix(".spend"))
        except OSError as exc:
            logger.error("spend journal publish pending error=%s", type(exc).__name__)
        try:
            _sync_directory(root)
        except OSError as exc:
            logger.error("spend journal sync pending error=%s", type(exc).__name__)
        return Ticket(path, handle)
    except BaseException:
        handle.close()
        Path(name).unlink(missing_ok=True)
        raise


def _read(path: Path) -> tuple[Ticket, SpendEntry] | None:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    handle = os.fdopen(fd, "rb")
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        info = os.fstat(fd)
        if not info.st_nlink:
            handle.close()
            return None
        if not stat.S_ISREG(info.st_mode) or info.st_size > 8192:
            raise ValueError("invalid journal record")
        raw = cipher.decrypt(handle.read().decode("ascii"), _keys())
        return Ticket(path, handle), _codec().validate_json(raw, strict=True)
    except BlockingIOError:
        handle.close()
        return None
    except BaseException:
        handle.close()
        raise


def _paths(root: Path) -> list[Path]:
    if not root.exists():
        return []
    _directory(root)
    # The writer might have died between fsync and rename. Only a fully
    # authenticated payload that is no longer locked can be replayed.
    return [*root.glob("charge-*.spend"), *root.glob("charge-*.writing")]


async def replay(root: Path, deliver: Callable[[SpendEntry], Awaitable[None]], limit: int) -> None:
    disconnected: set[UUID] = set()
    for path in await asyncio.to_thread(_paths, root):
        try:
            item = await asyncio.to_thread(_read, path)
            if item is None:
                continue
            ticket, entry = item
            with ticket.file:
                if entry.tenant_id in disconnected:
                    continue
                try:
                    await deliver(entry)
                except ConnectionError:
                    disconnected.add(entry.tenant_id)
                    raise
                ticket.acknowledge()
            limit -= 1
            if limit <= 0:
                break
        except Exception as exc:
            logger.error("spend journal pending error=%s", type(exc).__name__)
