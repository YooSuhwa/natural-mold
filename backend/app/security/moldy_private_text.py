"""Open only the temporary text bound to the caller's authorized private session row."""

from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.models.moldy import MoldyPrivateSession
from app.schemas.moldy_private import PrivateMessage
from app.security.cipher import decrypt, encrypt
from app.security.key_provider import get_active_key, get_keys


class _Address(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tenant_id: UUID
    org_id: UUID
    user_id: UUID
    login_id: UUID
    login_epoch: int
    policy_version: str
    model_id: UUID


class TemporaryText(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    session_id: UUID
    messages: list[PrivateMessage]
    receipts: dict[str, str]
    failed: set[str] = Field(default_factory=set)
    address: _Address | None = None


def _checked(row: MoldyPrivateSession, data: TemporaryText) -> TemporaryText:
    address = _Address.model_validate(row, from_attributes=True)
    if row.id != data.session_id or (data.address is not None and data.address != address):
        raise ValueError("Unavailable private text")
    return data.model_copy(update={"address": address})


def load_session_text(row: MoldyPrivateSession) -> TemporaryText:
    if not row.encrypted:
        return _checked(row, TemporaryText(session_id=row.id, messages=[], receipts={}))
    try:
        return _checked(row, TemporaryText.model_validate_json(decrypt(row.encrypted, get_keys())))
    except Exception:
        raise ValueError("Unavailable private text") from None


def save_session_text(row: MoldyPrivateSession, data: TemporaryText) -> None:
    row.encrypted = encrypt(_checked(row, data).model_dump_json(), get_active_key())
