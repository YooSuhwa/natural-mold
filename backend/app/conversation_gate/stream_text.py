"""Release verified display text from a single, still-growing native message."""

from __future__ import annotations

import re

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
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import Direction, GatePolicy
from app.guardrails.actions import LABELS, label
from app.marketplace.redaction import prepare_secret_values

# This optimization is specific to the local ko-pii and common rule signatures.
# A new detector revision must establish its own streaming boundary.
_STREAMING_REVISIONS = {"ko-pii-1.15.2+common-kr-v1", "ko-pii-1.15.2+common-kr-v2"}
# The protocol projector can reserialize an entire JSON container at its closing
# bracket. A Markdown label like [안내] cannot start an array of JSON values.
_POSSIBLE_JSON = re.compile(r'\s*(?:\{|\[\s*(?:\Z|[\[{"\]ntfIN0-9-]))')
# A slash between ASCII letters is not the start of an internal absolute path.
_PATH_SLASH = re.compile(r"(?<![A-Za-z])/|/(?![A-Za-z])")
# A compound word needs a following letter. Credentials such as an AWS key
# label can still acquire a colon or equals after arbitrarily many spaces.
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
    # ko-pii only turns on normalization when a non-ASCII or invisible
    # character arrives. A later delta can therefore reinterpret an earlier
    # ASCII digit/homoglyph sequence. Restrict early publication to the prefix
    # on which the raw and normalized detectors see the same characters.
    normalized, _ = normalize_unicode(raw)
    if normalized != raw:
        stable = next(
            (i for i, (a, b) in enumerate(zip(raw, normalized, strict=False)) if a != b),
            min(len(raw), len(normalized)),
        )
        prose_end = min(prose_end, stable)
    # The local address, personal-attribute and deterministic-name contexts look
    # ahead up to 25 characters. Leave 64 unchanged characters beyond the cut.
    limit = prose_end - _RIGHT_CONTEXT
    if secrets:
        # Exact injected credentials may themselves look like many complete
        # sentences. Any unfinished match begins inside this raw suffix.
        limit = min(limit, len(raw) - len(secrets[0]) + 1)
    if bearer := _OPEN_BEARER.search(raw):
        # ADR-021 normalizes the scheme and its whitespace once a body arrives.
        limit = min(limit, bearer.start())
    if limit <= 0:
        return 0
    # ko-pii can promote an earlier PERSON using a much later name in the document.
    # These lexical exclusions precede the dictionary lookup in ko-pii's
    # PERSON detector. Hold all remaining candidates for the final inspection.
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
    # Whitespace alone can occur inside keys, phone numbers, addresses and phrases.
    # A sentence ending in a letter, punctuation and whitespace closes all
    # such spans in normalization-stable text, including an unbounded email local part.
    end = 0
    # An initial run consisting exclusively of complete English words has no
    # Korean context or multiword common-pack signature. Requiring the actual
    # space protects the final word of an unterminated email or token.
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


async def checked_message_text(
    policy: GatePolicy, raw: str, *, direction: Direction, secrets: tuple[str, ...] | None = None
) -> str:
    """Apply both PII and run-secret policies to one assembled string."""
    if secrets is None:
        secrets = prepare_secret_values(get_run_secrets())
    # A block on the original finding takes precedence even when ADR-021 would
    # mask it inside a credential or a structured assignment.
    safe = await inspect_text(policy, raw, direction=direction)
    projected = _project_text(raw, secrets)
    if projected != raw:
        display = await inspect_text(policy, projected, direction=direction)
        if safe != raw:
            # Applying either transform first may hide a partially overlapping
            # match from the other (e.g. a bound secret inside a longer email).
            # Their visible characters must agree, regardless of mask spelling.
            protected_first = _project_text(
                _PII_PLACEHOLDER.sub(REDACTED_SENSITIVE_FIELD, safe), secrets
            )
            if protected_first != _PII_PLACEHOLDER.sub(REDACTED_SENSITIVE_FIELD, display):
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
        # A provisionally incomplete internal path can mask the entire scalar.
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
    # Once any text in the prefix is replaced, keep the rest until the final
    # inspection. Raw and safe offsets no longer identify the same message position.
    candidate = raw[:end]
    return candidate if safe.startswith(candidate) else released
