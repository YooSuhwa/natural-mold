"""Seal and authenticate database-scoped spend records across key rotations."""

from __future__ import annotations

import hmac
from functools import lru_cache
from typing import TYPE_CHECKING

from pydantic import TypeAdapter
from sqlalchemy.engine import make_url

from app.config import settings
from app.security import cipher, key_provider

if TYPE_CHECKING:
    from app.services.spend_writer import SpendEntry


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


def seal(entry: SpendEntry) -> bytes:
    return cipher.encrypt(_codec().dump_json(entry).decode(), _keys()[0]).encode("ascii")


def unseal(payload: bytes) -> SpendEntry:
    raw = cipher.decrypt(payload.decode("ascii"), _keys())
    return _codec().validate_json(raw, strict=True)
