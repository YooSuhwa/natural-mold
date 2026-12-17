"""Authenticate the image approval summary in the context of one batch item."""

import hmac
import json

from app.security import cipher, key_provider


def _keys(batch_id, position, fingerprint):
    scope = f"moldy/skill-image-preview/v1/{batch_id}/{position}/{fingerprint}".encode()
    return [
        cipher.CipherKey.from_hex(hmac.digest(k.raw, scope, "sha256").hex())
        for k in key_provider.get_keys()
    ]


def seal(summary: dict) -> str:
    return "v1:" + cipher.encrypt(json.dumps(summary), _keys(*summary["binding"])[0])


def unseal(item) -> dict:
    if item.preview.startswith("v1:"):
        raw = cipher.decrypt(
            item.preview[3:], _keys(item.batch_id, item.position, item.fingerprint)
        )
    else:
        raw = cipher.decrypt(item.preview, key_provider.get_keys())
    summary = json.loads(raw)
    if not isinstance(summary, dict) or set(summary) - {
        "binding",
        "offer",
        "provider",
        "model",
        "summary",
        "max",
        "reference_files",
    }:
        raise ValueError("invalid preview")
    return summary
