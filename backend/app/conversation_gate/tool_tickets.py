"""Short-lived, client-held proof of the values behind a protected user message."""

from __future__ import annotations

import hmac
import json
import re
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from uuid import UUID

from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import GatePolicy
from app.guardrails.actions import Applied, label
from app.security import cipher, key_provider

HEADER = "X-Moldy-Private-Inputs"
LETTERS = str.maketrans("0123456789abcdef", "ghijklmnopqrstuv")
MARKER = re.compile(r"\[(?:이메일|전화번호|이름|주소)\]#[1-9][0-9]?(?![0-9])")
_TTL = 900
_capture: ContextVar[tuple[OrgContext, UUID, list[str]] | None] = ContextVar(
    "private_input_capture", default=None
)


@contextmanager
def capture_turn(context: OrgContext, conversation_id: UUID) -> Iterator[list[str]]:
    issued: list[str] = []
    token = _capture.set((context, conversation_id, issued))
    try:
        yield issued
    finally:
        _capture.reset(token)


def source_key(message_id: str) -> str:
    return UUID(message_id).hex.translate(LETTERS)


def _keys(
    context: OrgContext, conversation_id: UUID, policy: GatePolicy, source: str
) -> list[cipher.CipherKey]:
    scope = json.dumps(
        [
            "chat-input-v1",
            str(context.tenant_id),
            str(context.org_id),
            str(context.user_id),
            str(conversation_id),
            policy.version,
            source,
        ]
    ).encode()
    return [
        cipher.CipherKey.from_hex(hmac.digest(k.raw, scope, "sha256").hex())
        for k in key_provider.get_keys()
    ]


def issue(policy: GatePolicy, message_id: str, text: str, applied: Applied) -> str:
    capture = _capture.get()
    if not capture or policy.surface != "web_chat" or MARKER.search(text):
        return applied.text
    context, conversation_id, issued = capture
    # Replace only the detector's own spans. Never interpret user-authored labels.
    values: dict[str, str] = {}
    markers: dict[tuple[str, str], str] = {}
    parts: list[str] = []
    offset = 0
    for span in applied.decisions:
        if span.action != "redact":
            return applied.text
        parts.append(text[offset : span.start])
        offset = span.end
        title = label(span.entity)
        marker = f"[{title}]"
        if span.entity in {"EMAIL", "PHONE", "PERSON", "ADDRESS"}:
            raw = text[span.start : span.end]
            marker = markers.setdefault((title, raw), f"[{title}]#{len(values) + 1}")
            values[marker] = raw
        parts.append(marker)
    if not values or len(values) > 99 or issued:
        return applied.text
    parts.append(text[offset:])
    source = source_key(message_id)
    body = json.dumps([int(time.time()) + _TTL, values], ensure_ascii=False)
    if len(body.encode()) > 2800:
        return applied.text
    encrypted = cipher.encrypt(body, _keys(context, conversation_id, policy, source)[0])
    issued.append(source + "." + encrypted)
    return "".join(parts)


def recover(
    policy: GatePolicy,
    context: OrgContext | None,
    conversation_id: UUID | None,
    tickets: str | None,
    source: str,
    labels: list[str],
) -> dict[str, str]:
    if context and conversation_id and tickets and len(tickets) <= 6000 and labels:
        for item in tickets.split(","):
            prefix, _, blob = item.partition(".")
            if prefix != source:
                continue
            try:
                expires, values = json.loads(
                    cipher.decrypt(blob, _keys(context, conversation_id, policy, source))
                )
                if time.time() < expires:
                    return {key: values[key] for key in labels}
            except (cipher.DecryptionError, ValueError, KeyError):
                pass
    raise GateRejected(GateReason.INVALID_ADMISSION)
