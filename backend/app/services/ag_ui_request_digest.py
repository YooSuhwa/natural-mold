"""Hash submitted JSON without applying the SDK's event-output serialization rules."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, field
from uuid import UUID

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import BaseModel

from app.conversation_gate.decisions import GateReason, GateRejected
from app.exceptions import ValidationError
from app.models.conversation_run_input import JsonValue
from app.security import key_provider

SHA256_VERSION = "sha256-v1"


@dataclass(frozen=True, slots=True)
class ReceiptDigests:
    new_version: str | None
    values: dict[str, str] = field(repr=False)

    def select(self, stored_version: str | None) -> tuple[str, str]:
        version = self.new_version if stored_version is None else stored_version
        if version is None or version not in self.values:
            raise GateRejected(GateReason.DIGEST_KEY_UNAVAILABLE)
        return version, self.values[version]


def receipt_digests(
    tenant_id: UUID, canonical_digest: str, *, prohibit_original: bool
) -> ReceiptDigests:
    """Precompute candidates before taking the execution lock, retaining no submitted text.

    The HMAC input is the 32-byte SHA-256 of the complete canonical submission. This keeps
    raw and SDK submissions, including explicit nulls, identical across digest versions.
    Only the selected digest and its version are written.
    """
    if re.fullmatch("[0-9a-f]{64}", canonical_digest) is None:
        raise ValueError("Expected a SHA-256 request digest")
    values = {SHA256_VERSION: canonical_digest}
    new_version = None if prohibit_original else SHA256_VERSION
    try:
        keys = key_provider.get_keys()
    except RuntimeError:
        # Preexisting SHA-256 receipts need no key. Any keyed selection must fail closed.
        keys = []
    for index, key in enumerate(keys):
        version = f"tenant-hmac-v1:{key.key_id}"
        material = HKDF(
            algorithm=hashes.SHA256(),
            length=32,
            salt=None,
            info=b"moldy-ag-ui-receipt-v1\x00" + tenant_id.bytes,
        ).derive(key.raw)
        values[version] = hmac.digest(material, bytes.fromhex(canonical_digest), "sha256").hex()
        if prohibit_original and index == 0:
            new_version = version
    return ReceiptDigests(new_version, values)


def _json_value(value: object) -> JsonValue:
    if isinstance(value, BaseModel):
        # The SDK intentionally elides optional nulls on output. Read only fields
        # the caller actually supplied, including explicit nulls and extensions.
        explicit = value.model_fields_set
        members = {
            field.serialization_alias or name: getattr(value, name)
            for name, field in type(value).model_fields.items()
            if name in explicit
        }
        members.update(value.model_extra or {})
        return _json_value(members)
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("Invalid JSON object key")
        return {key: _json_value(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_json_value(item) for item in value]
    if value is None or isinstance(value, (str, bool, int, float)):
        return value
    raise ValueError("Invalid JSON value")


def ag_ui_request_digest(value: object) -> str:
    try:
        encoded = json.dumps(
            _json_value(value),
            sort_keys=True,
            separators=(",", ":"),
            allow_nan=False,
            ensure_ascii=False,
        ).encode("utf-8")
    except (ValueError, TypeError, RecursionError) as exc:
        raise ValidationError("AG_UI_INVALID_INPUT", "Invalid AG-UI JSON input") from exc
    return hashlib.sha256(encoded).hexdigest()
