"""Release verified display text from a single, still-growing native message."""

from __future__ import annotations

import json
import re
from functools import partial

from ko_pii.context.particles import strip_trailing_particle
from ko_pii.core.unicode_norm import normalize_unicode
from ko_pii.dictionaries.common_words import is_common_word
from ko_pii.dictionaries.field_labels import FIELD_LABELS_NAME
from ko_pii.dictionaries.surnames import surname_prefix_len

from app.agent_runtime.offload_protocol_projection import project_offload_egress_data
from app.agent_runtime.offload_protocol_string_projection import contains_internal_offload_marker
from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD, redact_protocol_data
from app.agent_runtime.run_secrets import get_run_secrets
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_model_system, inspect_text
from app.conversation_gate.policy import Direction, GatePolicy
from app.guardrails.actions import LABELS, label
from app.marketplace.redaction import prepare_secret_values

_STREAMING_REVISIONS = {
    "ko-pii-1.15.2+common-kr-v1",
    "ko-pii-1.15.2+common-kr-v2",
    "ko-pii-1.15.2+common-kr-v3",
}
_POSSIBLE_JSON = re.compile(r'\s*(?:\{|\[\s*(?:\Z|[\[{"\]ntfIN0-9-]))')
_PATH_SLASH = re.compile(r"(?<![A-Za-z])/|/(?![A-Za-z])")
_ENGLISH_WORDS = re.compile(r"(?:[A-Za-z]+(?:[_/][A-Za-z]+)+ +(?=[A-Za-z])|[A-Za-z]+ +)+")
_SENTENCE_END = re.compile(r"(?<=[A-Za-z가-힣一-鿿])[.!?。][ \t\r\n]+")
_KOREAN_TOKEN = re.compile(r"(?<![가-힣])[가-힣]{2,6}(?![가-힣])")
_OPEN_BEARER = re.compile(r"\bBearer\s*\Z", re.IGNORECASE)
_RIGHT_CONTEXT = 64
_PII_PLACEHOLDER = re.compile(
    "|".join(re.escape(f"[{name}]") for name in {*LABELS.values(), label("")})
)


def _complete_prose_end(raw: str, secrets: tuple[str, ...]) -> int:
    """Stop before identifiers, normalization-sensitive text and potential document-level names."""
    if _POSSIBLE_JSON.match(raw):
        return 0
    prose_end = len(raw)
    if path := _PATH_SLASH.search(raw):
        prose_end = path.start()
    normalized, _ = normalize_unicode(raw)
    if normalized != raw:
        stable = next(
            (i for i, (a, b) in enumerate(zip(raw, normalized, strict=False)) if a != b),
            min(len(raw), len(normalized)),
        )
        prose_end = min(prose_end, stable)
    limit = prose_end - _RIGHT_CONTEXT
    if secrets:
        limit = min(limit, len(raw) - len(secrets[0]) + 1)
    if bearer := _OPEN_BEARER.search(raw):
        limit = min(limit, bearer.start())
    if limit <= 0:
        return 0
    for token in _KOREAN_TOKEN.finditer(raw, 0, prose_end):
        if token.start() >= limit:
            break
        stem, _ = strip_trailing_particle(token.group())
        before = raw[max(0, token.start() - 10) : token.start()]
        if (
            2 <= len(stem) <= 4
            and not is_common_word(stem)
            and (surname_prefix_len(stem) or any(label in before for label in FIELD_LABELS_NAME))
        ):
            limit = token.start()
            break
    end = 0
    english = _ENGLISH_WORDS.match(raw, 0, limit)
    if english:
        end = english.end()
    for match in _SENTENCE_END.finditer(raw, 0, limit):
        end = max(end, match.end())
    return end


def _project_text(text: str, secrets: tuple[str, ...]) -> str:
    try:
        masked = redact_protocol_data("messages", text, redact_memory=False, secret_values=secrets)
        projected = project_offload_egress_data(masked)
        if not isinstance(projected, str):
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        return projected
    except (RecursionError, TypeError, ValueError):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None


def _matches_projection(masked: str, projected: str) -> bool:
    """The protocol compacts JSON only when it replaces a field, even for an already masked copy."""
    if masked == projected:
        return True
    if not _POSSIBLE_JSON.match(masked):
        return False
    try:
        return (
            json.dumps(json.loads(masked), ensure_ascii=False, separators=(",", ":")) == projected
        )
    except (ValueError, TypeError, RecursionError):
        return False


async def checked_message_text(
    policy: GatePolicy,
    raw: str,
    *,
    direction: Direction,
    secrets: tuple[str, ...] | None = None,
    model_system: bool = False,
    own_chat: bool = False,
) -> str:
    """Apply both PII and run-secret policies to one assembled string."""
    if secrets is None:
        secrets = prepare_secret_values(get_run_secrets())
    inspect = inspect_model_system if model_system else partial(inspect_text, own_chat=own_chat)
    safe = await inspect(policy, raw, direction=direction)
    projected = _project_text(raw, secrets)
    if projected != raw:
        display = await inspect(policy, projected, direction=direction)
        if safe != raw:
            protected_first = _project_text(
                _PII_PLACEHOLDER.sub(REDACTED_SENSITIVE_FIELD, safe), secrets
            )
            if not _matches_projection(
                protected_first, _PII_PLACEHOLDER.sub(REDACTED_SENSITIVE_FIELD, display)
            ):
                raise GateRejected(GateReason.POLICY_BLOCKED)
        safe = display
    return safe


def allows_progressive_text(policy: GatePolicy) -> bool:
    """Whether the current egress policy can release any text before completion."""
    return (
        policy.detector_version in _STREAMING_REVISIONS
        and policy.required_detector == "common"
        and policy.output_hold != "complete"
        and not (
            policy.mode == "enforce"
            and (
                policy.action == "block"
                or any(action == "block" for _, action in policy.entity_actions)
            )
        )
        and not any(rule.direction == "egress" for rule in policy.minimums)
    )


async def checked_prefix(policy: GatePolicy, raw: str, released: str, *, final: bool) -> str:
    """Return the complete safe prefix. The caller emits only its newly added suffix."""
    secrets = prepare_secret_values(get_run_secrets())
    end = len(raw)
    if not final:
        if not allows_progressive_text(policy) or contains_internal_offload_marker(raw):
            return released
        end = _complete_prose_end(raw, secrets)
        if end <= len(released):
            return released
    safe = await checked_message_text(policy, raw, direction="egress", secrets=secrets)
    if not safe.startswith(released):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    if final:
        return safe
    candidate = raw[:end]
    return candidate if safe.startswith(candidate) else released
