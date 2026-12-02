"""Storage boundary for private commands accepted for a run.

Both formats authenticate the command's purpose (an AG-UI command receipt by default) and
its server-issued coordinates. Callers supply the command identity; this boundary owns
the keys and associated data.
"""

from __future__ import annotations

import hmac
import json
from dataclasses import dataclass
from uuid import UUID

from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.conversation_gate.ingress import Admitted, admit_unenforced, require_admitted
from app.conversation_gate.policy import GateScope
from app.security import cipher, key_provider, tenant_keys


@dataclass(frozen=True)
class DeliveryIdentity:
    tenant_id: UUID
    org_id: UUID
    user_id: UUID
    conversation_id: UUID
    public_run_id: str
    run_id: UUID
    source: str
    parent_run_id: UUID | None
    checkpoint_id: str
    # Where the sealed command is stored: a blob sealed for one place opens nowhere else.
    purpose: str = "ag_ui_command_receipts.delivery_encrypted.v1"


def _binding(identity: DeliveryIdentity) -> str:
    # Ordered JSON keeps opaque public IDs and checkpoint IDs unambiguous.
    return json.dumps(
        [
            identity.purpose,
            str(identity.tenant_id),
            str(identity.org_id),
            str(identity.user_id),
            str(identity.conversation_id),
            identity.public_run_id,
            str(identity.run_id),
            identity.source,
            str(identity.parent_run_id) if identity.parent_run_id is not None else None,
            identity.checkpoint_id,
        ],
        separators=(",", ":"),
    )


class InvalidDelivery(Exception):
    """A worker cannot authenticate or decode the accepted command's private input."""


class _Envelope(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)

    binding: str
    payload: JsonValue


def _instance_delivery_key(key: cipher.CipherKey, binding: str) -> cipher.CipherKey:
    # Format 0x01 has no AAD. Derive a scoped subkey so even a valid ciphertext
    # from another instance-key consumer cannot be opened as a worker command.
    material = hmac.digest(key.raw, binding.encode("ascii"), "sha256")
    return cipher.CipherKey.from_hex(material.hex())


def _envelope(identity: DeliveryIdentity, payload: object) -> _Envelope:
    try:
        return _Envelope.model_validate({"binding": _binding(identity), "payload": payload})
    except (ValueError, TypeError, RecursionError):
        raise InvalidDelivery("Invalid AG-UI delivery payload") from None


def _scope(identity: DeliveryIdentity) -> GateScope:
    return GateScope(
        identity.tenant_id,
        identity.org_id,
        identity.user_id,
        identity.conversation_id,
        "delivery",
        identity.source,
    )


async def admit_private_delivery(
    db: AsyncSession, identity: DeliveryIdentity, payload: object
) -> str:
    envelope = _envelope(identity, payload)
    admitted = admit_unenforced(_scope(identity), envelope.model_dump())
    return await seal_delivery(db, identity, envelope.payload, admitted=admitted)


async def seal_delivery(
    db: AsyncSession,
    identity: DeliveryIdentity,
    payload: object,
    *,
    admitted: Admitted | None = None,
    policy_version: str | None = None,
) -> str:
    envelope = _envelope(identity, payload)
    body = envelope.model_dump()
    require_admitted(admitted, _scope(identity), body, policy_version=policy_version)
    binding = envelope.binding
    plaintext = json.dumps(body, separators=(",", ":"), allow_nan=False)
    if settings.tenant_data_keys_enabled:
        key = await tenant_keys.ensure_active_key(db, identity.tenant_id)
        return cipher.encrypt_tenant(
            plaintext, data_key=key.raw, key_id=key.key_id, aad=binding.encode("ascii")
        )
    return cipher.encrypt(plaintext, _instance_delivery_key(key_provider.get_active_key(), binding))


async def open_delivery(db: AsyncSession, identity: DeliveryIdentity, blob: str) -> JsonValue:
    binding = _binding(identity)
    try:
        key_id = cipher.tenant_blob_key_id(blob) if cipher.blob_version(blob) == 2 else None
    except cipher.DecryptionError:
        raise InvalidDelivery("Invalid AG-UI delivery") from None

    key = None
    if key_id is not None:
        try:
            key = await tenant_keys.get_key(db, identity.tenant_id, key_id)
        except (tenant_keys.TenantKeyDestroyedError, tenant_keys.TenantKeyNotFoundError):
            raise InvalidDelivery("Invalid AG-UI delivery") from None

    try:
        if key is not None:
            plaintext = cipher.decrypt_tenant(blob, data_key=key.raw, aad=binding.encode("ascii"))
        else:
            keys = [
                _instance_delivery_key(instance, binding) for instance in key_provider.get_keys()
            ]
            plaintext = cipher.decrypt(blob, keys)
        envelope = _Envelope.model_validate_json(plaintext)
    except (cipher.DecryptionError, ValidationError, UnicodeError, RecursionError):
        raise InvalidDelivery("Invalid AG-UI delivery") from None
    if envelope.binding != binding:
        raise InvalidDelivery("Invalid AG-UI delivery")
    return envelope.payload
