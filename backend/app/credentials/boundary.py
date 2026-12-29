"""The only place credential ciphertext is opened outside the storage layer (11.3; F-10).

Every caller names why it opens a credential (``DecryptPurpose``); the storage layer
(``credentials/service.py``, ``tenant_encryption.py``, ``security/``) keeps its own
primitives. ``tests/authz/test_f10_decrypt_boundary.py`` fails when any other module
calls a decryption primitive directly.

Purposes and who judges them (11.3 table):

* ``run`` — agent runs, through ``run_resolution`` (mode, binding and ``can_use``
  decided there).
* ``redaction`` — read-only resolution for response masking; makes no decision.
* ``refresh`` — OAuth refresh/authorization (``credentials/oauth_refresh``,
  ``oauth_service``); the caller already holds the row it may use.
* ``probe`` — tests, health checks and model discovery after the requester's
  ``credential#can_use``/``can_edit`` gate.
* ``system`` — operator credentials for service flows only.
* ``install`` — marketplace credential requirement checks at install time.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from typing import Any, Literal

from sqlalchemy import ColumnElement, and_

from app.credentials import service as credential_service
from app.exceptions import AppError
from app.models.credential import Credential

DecryptPurpose = Literal["run", "redaction", "refresh", "probe", "system", "install"]
CredentialMode = Literal["shared", "per_user", "system"]


class SecretValues:
    """Decrypted values; never printed. Hand them to ``run_secrets``, never persist."""

    __slots__ = ("_data",)

    def __init__(self, data: Mapping[str, Any] | None) -> None:
        self._data = None if data is None else dict(data)

    def reveal(self) -> dict[str, Any] | None:
        return None if self._data is None else dict(self._data)

    def __repr__(self) -> str:
        return "SecretValues(<redacted>)"

    __str__ = __repr__


@dataclass(frozen=True)
class ResolvedCredential:
    """One run's resolution of a tool/MCP server credential (11.3).

    ``revision``: a room run's pin of the connection; ``connection_revision``: the same
    for an OAuth credential whose tokens the platform refreshes, in every run (the
    recovery pin of its tool, ``recovery_runtime_digest``)."""

    credential_id: uuid.UUID
    mode: CredentialMode
    resource_type: str
    resource_id: uuid.UUID
    resource_owner_id: uuid.UUID | None
    credential_subject_id: uuid.UUID | None
    allowed_hosts: tuple[str, ...]
    values: SecretValues = field(repr=False)
    revision: str | None = None
    connection_revision: str | None = None
    credential_read_at: str | None = None
    execution_revision: str | None = None
    profile_id: uuid.UUID | None = None
    definition_key: str | None = None


def has_expired(credential: Credential, *, today: date | None = None) -> bool:
    """The key remains usable through the end of the named UTC calendar day."""
    end = getattr(credential, "expires_on", None)
    return (
        isinstance(end, date)
        and credential.definition_key not in credential_service.OAUTH_DEFINITIONS
        and end < (today or datetime.now(UTC).date())
    )


def expired_key(today: date) -> ColumnElement[bool]:
    return and_(
        Credential.expires_on.is_not(None),
        Credential.expires_on < today,
        Credential.definition_key.not_in(credential_service.OAUTH_DEFINITIONS),
    )


def current_first() -> tuple[ColumnElement[Any], ColumnElement[Any]]:
    """The order in which a run picks a key by itself: the newest, expired ones after the rest."""
    return expired_key(datetime.now(UTC).date()), Credential.created_at.desc()


def require_current(credential: Credential) -> None:
    if has_expired(credential):
        raise AppError(
            "credential_expired",
            "키의 만료일이 지났어요. 연결 설정에서 새 키로 교체해 주세요.",
            403,
        )


async def open_values(credential: Credential, purpose: DecryptPurpose) -> dict[str, Any]:
    """Decrypt ``credential`` (external references resolved) for ``purpose``."""
    if purpose not in {"redaction", "refresh"}:
        require_current(credential)
    return await credential_service.decrypt_with_external(credential)


__all__ = [
    "CredentialMode",
    "DecryptPurpose",
    "ResolvedCredential",
    "SecretValues",
    "current_first",
    "expired_key",
    "open_values",
    "has_expired",
    "require_current",
]
