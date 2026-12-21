from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.models.moldy_access import PrivateDraft
from app.security.cipher import decrypt, encrypt
from app.security.key_provider import get_active_key, get_keys


class DraftBindingMismatch(ValueError):
    pass


class _SealedCopy(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    id: UUID
    preference_id: UUID
    command_id: UUID
    user_id: UUID
    org_id: UUID
    tenant_id: UUID
    text: str


def _copy(row: PrivateDraft, text: str) -> _SealedCopy:
    return _SealedCopy(
        id=row.id,
        preference_id=row.preference_id,
        command_id=row.command_id,
        user_id=row.user_id,
        org_id=row.org_id,
        tenant_id=row.tenant_id,
        text=text,
    )


def seal_copy(row: PrivateDraft, text: str) -> str:
    return encrypt(_copy(row, text).model_dump_json(), get_active_key())


def open_copy(row: PrivateDraft) -> str:
    data = _SealedCopy.model_validate_json(decrypt(row.encrypted, get_keys()))
    if data != _copy(row, data.text):
        raise DraftBindingMismatch("Unavailable private copy")
    return data.text
