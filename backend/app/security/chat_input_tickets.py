from __future__ import annotations

import hmac
import json
from uuid import UUID

from app.authz.org_context import OrgContext
from app.security import cipher, key_provider


def _keys(
    context: OrgContext, conversation_id: UUID, policy_version: str, source: str
) -> list[cipher.CipherKey]:
    scope = json.dumps(
        [
            "chat-input-v1",
            str(context.tenant_id),
            str(context.org_id),
            str(context.user_id),
            str(conversation_id),
            policy_version,
            source,
        ]
    ).encode()
    return [
        cipher.CipherKey.from_hex(hmac.digest(k.raw, scope, "sha256").hex())
        for k in key_provider.get_keys()
    ]


def seal_input_ticket(
    body: str, context: OrgContext, conversation_id: UUID, policy_version: str, source: str
) -> str:
    return cipher.encrypt(body, _keys(context, conversation_id, policy_version, source)[0])


def open_input_ticket(
    blob: str, context: OrgContext, conversation_id: UUID, policy_version: str, source: str
) -> str:
    try:
        return cipher.decrypt(blob, _keys(context, conversation_id, policy_version, source))
    except cipher.DecryptionError:
        raise ValueError("Invalid chat input ticket") from None
