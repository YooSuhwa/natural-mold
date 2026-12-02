"""Release verified display text from a single, still-growing native message."""

from __future__ import annotations

import re

from ko_pii.context.particles import strip_trailing_particle
from ko_pii.dictionaries.common_words import is_common_word
from ko_pii.dictionaries.field_labels import FIELD_LABELS_NAME
from ko_pii.dictionaries.surnames import surname_prefix_len

from app.agent_runtime.offload_protocol_projection import project_offload_egress_data
from app.agent_runtime.protocol_redaction import REDACTED_SENSITIVE_FIELD, redact_protocol_data
from app.agent_runtime.run_secrets import get_run_secrets
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import Direction, GatePolicy
from app.guardrails.actions import LABELS, label
from app.marketplace.redaction import prepare_secret_values

# This optimization is specific to the local ko-pii and common rule signatures.
# A new detector revision must establish its own streaming boundary.
_STREAMING_REVISION = "ko-pii-1.15.2+common-kr-v1"
# A decimal list marker starts a line and is already terminated. Free-form
# digit runs may fold Latin homoglyphs when later text activates normalization.
_PLAIN_PROSE = re.compile(r"(?:[A-Za-z가-힣 .,!?;\n#*>`-]|^[0-9]{1,6}[.)] )+", re.MULTILINE)
_ENGLISH_WORDS = re.compile(r"(?:[A-Za-z]+ +)+")
_SENTENCE_END = re.compile(r"(?<=[A-Za-z가-힣])[.!?][ \n]+")
_KOREAN_TOKEN = re.compile(r"(?<![가-힣])[가-힣]{2,6}(?![가-힣])")
_OPEN_BEARER = re.compile(r"\bBearer\s*\Z", re.IGNORECASE)
_RIGHT_CONTEXT = 64
_PII_PLACEHOLDER = re.compile(
    "|".join(re.escape(f"[{name}]") for name in {*LABELS.values(), label("")})
)


def _complete_prose_end(raw: str, secrets: tuple[str, ...]) -> int:
    """Stop before identifiers, normalization-sensitive text and potential document-level names."""
    prose = _PLAIN_PROSE.match(raw)
    if prose is None:
        return 0
    # The local address, personal-attribute and deterministic-name contexts look
    # ahead up to 25 characters. Leave 64 unchanged characters beyond the cut.
    limit = prose.end() - _RIGHT_CONTEXT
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
    for token in _KOREAN_TOKEN.finditer(raw, 0, prose.end()):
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
    # such spans in this restricted alphabet, including an unbounded email local part.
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


async def checked_prefix(policy: GatePolicy, raw: str, released: str, *, final: bool) -> str:
    """Return the complete safe prefix. The caller emits only its newly added suffix."""
    secrets = prepare_secret_values(get_run_secrets())
    end = len(raw)
    if not final:
        if (
            policy.detector_version != _STREAMING_REVISION
            or policy.required_detector != "common"
            or policy.action == "block"
            or any(rule.direction == "egress" for rule in policy.minimums)
            or "/" in raw  # An unfinished offload path can temporarily mask the entire scalar.
        ):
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
