"""In-process admission result checked again against the exact value a sink will write."""

from __future__ import annotations

import asyncio
import hmac
import json
import secrets
import unicodedata
from dataclasses import dataclass, field
from typing import Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.conversation_gate import policy as policies
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.policy import LOCAL_DETECTOR_VERSION, Direction, GatePolicy, GateScope
from app.exceptions import AppError
from app.guardrails.actions import apply
from app.guardrails.detectors import detect
from app.guardrails.rules import Rule, RuleSet
from app.models.conversation_run_input import JsonValue
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES

_PROOF_KEY: Final = secrets.token_bytes(32)
INSPECTION_TIMEOUT_SECONDS: Final = 2.0
_LOCAL_PACKS = ("common", "kr")
_REDACT_RULES = RuleSet(
    "conversation-gate",
    1,
    (Rule("pii", (*_LOCAL_PACKS, "jailbreak"), frozenset({"input"}), "redact"),),
)


@dataclass(frozen=True, slots=True)
class Admitted:
    scope: GateScope
    policy_version: str
    outcome: Literal["allowed", "redacted"]
    value_sha256: str
    inspection_status: Literal["not_required", "complete"]
    detector_version: str | None
    policy: GatePolicy | None
    signature: bytes = field(repr=False)


def _seal(
    scope: GateScope,
    version: str,
    outcome: str,
    digest: str,
    status: str,
    detector: str | None,
) -> bytes:
    bound = [
        scope.tenant_id.hex,
        scope.org_id.hex,
        scope.user_id.hex,
        scope.conversation_id.hex,
        scope.purpose,
        scope.source,
        scope.path,
        version,
        outcome,
        digest,
        status,
        detector,
    ]
    return hmac.digest(_PROOF_KEY, json.dumps(bound, separators=(",", ":")).encode(), "sha256")


def _value_digest(value: object) -> str:
    try:
        return ag_ui_request_digest(value)
    except AppError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None


def _proof(
    scope: GateScope,
    value: object,
    version: str,
    outcome: Literal["allowed", "redacted"],
    status: Literal["not_required", "complete"],
    detector: str | None,
    policy: GatePolicy | None = None,
) -> Admitted:
    digest = _value_digest(value)
    seal = _seal(scope, version, outcome, digest, status, detector)
    return Admitted(scope, version, outcome, digest, status, detector, policy, seal)


def _compatibility_available(scope: GateScope) -> bool:
    return not policies.product_path_integrated(scope.path)


def admit_unenforced(scope: GateScope, value: object) -> Admitted:
    if not _compatibility_available(scope):
        raise GateRejected(GateReason.STALE_POLICY)
    return _proof(
        scope,
        value,
        policies.compatibility_version(scope.tenant_id),
        "allowed",
        "not_required",
        None,
    )


def validate_proof(proof: object) -> Admitted:
    if not isinstance(proof, Admitted) or not isinstance(proof.signature, bytes):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if not hmac.compare_digest(
        proof.signature,
        _seal(
            proof.scope,
            proof.policy_version,
            proof.outcome,
            proof.value_sha256,
            proof.inspection_status,
            proof.detector_version,
        ),
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    expected = (
        proof.policy.version
        if proof.policy
        else policies.compatibility_version(proof.scope.tenant_id)
    )
    if proof.policy_version != expected or (
        proof.policy and proof.policy.tenant_id != proof.scope.tenant_id
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return proof


def require_admitted(
    proof: object, scope: GateScope, value: object, *, policy_version: str | None = None
) -> Admitted:
    proof = validate_proof(proof)
    if proof.scope != scope or proof.value_sha256 != _value_digest(value):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if proof.policy is None and not _compatibility_available(scope):
        raise GateRejected(GateReason.STALE_POLICY)
    if policy_version is None:
        policy_version = policies.compatibility_version(scope.tenant_id)
    if proof.policy_version != policy_version:
        raise GateRejected(GateReason.STALE_POLICY)
    return proof


async def inspect_text(
    policy: GatePolicy, text: str, *, identifier: bool = False, direction: Direction = "ingress"
) -> str:
    if policy.mode == "off":
        return text
    minimums = [rule for rule in policy.minimums if rule.direction == direction]
    packs = set(_LOCAL_PACKS).union(*(rule.packs for rule in minimums))
    if (
        policy.detector_version != LOCAL_DETECTOR_VERSION
        or policy.required_detector != "common"
        or not packs <= {"common", "kr", "jailbreak"}
    ):
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
    if identifier and any(unicodedata.category(c) in {"Cc", "Cs"} for c in text):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    try:
        size = len(text.encode())
    except UnicodeEncodeError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    if size > MAX_QUEUE_INPUT_BYTES:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            found = await asyncio.to_thread(detect, text, sorted(packs))
            if any(
                not 0 <= finding.start < finding.end <= len(text) or finding.pack not in packs
                for finding in found
            ):
                raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
            mandatory = [
                (finding, rule)
                for finding in found
                for rule in minimums
                if finding.pack in rule.packs
                and (rule.entities is None or finding.entity in rule.entities)
            ]
            if any(rule.action == "block" for finding, rule in mandatory):
                raise GateRejected(GateReason.POLICY_BLOCKED)
            if policy.mode == "observe":
                found = [finding for finding, rule in mandatory]
            else:
                found = [finding for finding in found if finding.pack in _LOCAL_PACKS] + [
                    finding for finding, rule in mandatory
                ]
            if not found:
                return text
            if identifier or (policy.mode == "enforce" and policy.action == "block"):
                raise GateRejected(GateReason.POLICY_BLOCKED)
            return apply(text, found, _REDACT_RULES, "input", b"").text
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None
    except GateRejected:
        raise
    except Exception:
        # Detector exceptions may contain the original text.
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE) from None


async def inspect_public_run_id(policy: GatePolicy, run_id: str) -> None:
    """The receipt service still checks conflicts with physical IDs and command bindings."""
    if (
        not 1 <= len(run_id) <= 200
        or run_id.startswith("mctl1:")
        or any(unicodedata.category(c) in {"Cc", "Cs"} for c in run_id)
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    await inspect_text(policy, run_id, identifier=True)


class _StrictFields(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)


class _UserMessage(_StrictFields):
    role: Literal["user"]
    id: str = Field(min_length=1, max_length=200)
    content: str


class _TextInput(_StrictFields):
    messages: list[_UserMessage] = Field(min_length=1, max_length=1)


class _TextPost(_StrictFields):
    client_request_id: str = Field(min_length=1, max_length=200)
    input_payload: _TextInput
    attachment_ids: list[str] = Field(max_length=0)
    checkpoint_id: str | None
    priority: int
    input_id: str | None


async def admit(
    policy: GatePolicy,
    scope: GateScope,
    value: dict[str, JsonValue],
) -> tuple[dict[str, JsonValue], Admitted]:
    """Inspect one complete ordinary text post, before any execution lock is acquired."""
    if scope.tenant_id != policy.tenant_id:
        raise GateRejected(GateReason.STALE_POLICY)
    if policy.mode == "off":
        return value, _proof(scope, value, policy.version, "allowed", "not_required", None, policy)
    if scope.purpose != "inbox" or scope.source != "chat" or scope.path != "web_ingress":
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    try:
        if (
            len(
                json.dumps(
                    value, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                ).encode()
            )
            > MAX_QUEUE_INPUT_BYTES
        ):
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        post = _TextPost.model_validate(value)
        if post.input_id is not None:
            UUID(post.input_id)
    except (ValidationError, ValueError, TypeError, RecursionError):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    message = post.input_payload.messages[0]
    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            for identifier in (post.client_request_id, post.checkpoint_id, message.id):
                if identifier is not None:
                    await inspect_text(policy, identifier, identifier=True)
            safe = await inspect_text(policy, message.content)
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None
    outcome = "allowed" if message.content == safe else "redacted"
    message.content = safe
    result = post.model_dump(mode="json")
    return result, _proof(
        scope, result, policy.version, outcome, "complete", policy.detector_version, policy
    )
