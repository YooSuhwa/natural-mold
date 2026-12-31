"""In-process admission result checked again against the exact value a sink will write."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import re
import secrets
import unicodedata
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Any, Final, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.agent_runtime.message_ids import without_auto_prefix
from app.agent_runtime.offload_protocol_string_projection import contains_internal_offload_marker
from app.agent_runtime.protocol_redaction import redact_protocol_data
from app.conversation_gate import policy as policies
from app.conversation_gate.approval_ids import ApprovalIssuance
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.korean_detector import required_findings, uses_contextual_name_rules
from app.conversation_gate.policy import (
    LOCAL_DETECTOR_PACKS,
    Direction,
    GatePolicy,
    GateScope,
    saved_content_policy,
)
from app.conversation_gate.reviewed_edits import reviewed_arguments
from app.conversation_gate.server_ids import server_ids
from app.conversation_gate.shipped_skills import in_shipped_guide
from app.conversation_gate.web_names import declared_names
from app.exceptions import AppError
from app.guardrails.actions import apply
from app.guardrails.detectors import PURPOSE_MODIFIERS, Finding, detect, number_text
from app.guardrails.rules import Rule, RuleSet, matches_pack
from app.models.conversation_run_input import JsonValue
from app.schemas.chat_resource_context import (
    INTERNAL_RESOURCE_CONTEXT_KEY,
    FrozenChatResourceContext,
)
from app.schemas.conversation_gate import MAX_OBSERVED_COUNT, PII_ENTITIES, ROOM_GATE_PATHS
from app.services.ag_ui_request_digest import ag_ui_request_digest
from app.services.ag_ui_start_input import retry_request_id, start_message_id, web_request_id
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES, MAX_QUEUE_INPUT_DEPTH

_PROOF_KEY: Final = secrets.token_bytes(32)
INSPECTION_TIMEOUT_SECONDS: Final = 2.0
_MAX_CLEAN_SCANS: Final = 2048
_NOUN_AS_NAME = re.compile(
    r"(?<!\w)(?:(?:이름|성명)(?:은|이|[ \t]*[:：])|저는|나는)[ \t]*"
    rf"(표식|{'|'.join(sorted(PURPOSE_MODIFIERS))})(?:입니다|이에요|이야|이라고[ \t]+합니다)?(?!\w)"
)
_REDACT_RULES = RuleSet(
    "conversation-gate",
    1,
    (
        Rule(
            "pii", (*LOCAL_DETECTOR_PACKS, "kr_model", "jailbreak"), frozenset({"input"}), "redact"
        ),
    ),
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
    observed_counts: tuple[tuple[str, int], ...] = ()


def _seal(
    scope: GateScope,
    version: str,
    outcome: str,
    digest: str,
    status: str,
    detector: str | None,
    observed_counts: tuple[tuple[str, int], ...],
) -> bytes:
    bound = [
        scope.tenant_id.hex,
        scope.org_id.hex,
        scope.user_id.hex,
        scope.conversation_id.hex,
        scope.purpose,
        scope.source,
        scope.path,
        scope.sender,
        version,
        outcome,
        digest,
        status,
        detector,
        observed_counts,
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
    observed_counts: tuple[tuple[str, int], ...] = (),
) -> Admitted:
    digest = _value_digest(value)
    seal = _seal(scope, version, outcome, digest, status, detector, observed_counts)
    return Admitted(
        scope, version, outcome, digest, status, detector, policy, seal, observed_counts
    )


def _compatibility_available(scope: GateScope) -> bool:
    return scope.path not in ROOM_GATE_PATHS and not policies.product_path_integrated(scope.path)


async def admit_input(
    policy: GatePolicy, scope: GateScope, value: dict[str, Any]
) -> tuple[dict[str, Any], Admitted]:
    """Inspect content while binding the complete envelope, origin and sender to one proof."""
    if scope.tenant_id != policy.tenant_id:
        raise GateRejected(GateReason.STALE_POLICY)
    if scope.path in ROOM_GATE_PATHS or (
        scope.path == "web_ingress" and policies.product_path_integrated(scope.path)
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    if policy.mode == "off":
        if scope.path == "web_ingress":
            return value, _proof(
                scope,
                value,
                policies.compatibility_version(scope.tenant_id),
                "allowed",
                "not_required",
                None,
            )
        return value, _proof(scope, value, policy.version, "allowed", "not_required", None, policy)
    if not policies.product_path_integrated("web_ingress") and policy.surface != "room_text":
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    observed: Counter[str] = Counter()
    given = server_ids(value.get("payload")) if scope.purpose == "delivery" else frozenset()
    reviewed = (
        reviewed_arguments(value.get("payload")) if scope.purpose == "delivery" else frozenset()
    )

    async def inspect(item: Any, depth: int = 0, *, key: str = "") -> Any:
        if depth > MAX_QUEUE_INPUT_DEPTH:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
        if isinstance(item, str):
            if item in given:
                return item
            if (
                scope.purpose in {"inbox", "delivery"}
                and key
                in {
                    "id",
                    "from-conversation",
                    "task-id",
                    "attachment_ids",
                    "expected_head",
                    "interrupt_id",
                    "delivery",
                    "team",
                    "task",
                    "question",
                    "answer",
                    "checkpoint",
                }
                and canonical_runtime_uuid(item)
            ):
                return await inspect_text(policy, item, identifier="server")
            if (
                scope.purpose == "delivery"
                and depth == 1
                and key in {"web_policy_version", "room_slot_digest", "slot"}
                and re.fullmatch("[0-9a-f]{64}", item)
            ):
                return item
            safe, counts = await inspect_with_observations(policy, item)
            observed.update(dict(counts))
            return safe
        if (
            scope.purpose == "input"
            and isinstance(item, int | float)
            and not isinstance(item, bool)
        ):
            digits = number_text(item)
            safe = await inspect(digits, depth, key=key)
            return item if safe == digits else safe
        if isinstance(item, list):
            return [await inspect(part, depth + 1, key=key) for part in item]
        if isinstance(item, dict):
            if id(item) in reviewed:
                return item
            result = {}
            for key, part in item.items():
                if not isinstance(key, str):
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                if key not in given:
                    await inspect_text(policy, key, identifier="runtime")
                result[key] = await inspect(part, depth + 1, key=key)
            return result
        return item

    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            if scope.purpose == "input":
                result = await inspect(value)
            elif scope.purpose == "preview":
                result = {**value, "input_preview": await inspect(value["input_preview"])}
            elif scope.purpose == "delivery":
                payload = value["payload"]
                if (
                    scope.path == "ag_ui_command_receipts.delivery_encrypted.v1"
                    and scope.source == "resume"
                    and isinstance(payload, dict)
                ):
                    from app.conversation_gate.private_inputs import read_delivery

                    public = dict(payload)
                    control = {
                        name: public.pop(name)
                        for name in (
                            "interruptIds",
                            "approvalRequestIds",
                            "inheritedApprovalRequestIds",
                        )
                        if name in public
                    }
                    if "privateInputs" in public:
                        control["privateInputs"] = read_delivery(public.pop("privateInputs"))
                    payload = {**await inspect(public), **control}
                else:
                    payload = await inspect(payload)
                result = {**value, "payload": payload}
            else:
                result = dict(value)
                for field_name in (
                    "text",
                    "resources",
                    "queued_extras",
                    "details",
                    "input_payload",
                ):
                    if field_name not in value:
                        continue
                    content = value[field_name]
                    if (
                        field_name == "input_payload"
                        and scope.source in {"edit", "regenerate", "resume"}
                        and isinstance(content, dict)
                        and set(content) == {"sealed"}
                    ):
                        continue
                    result[field_name] = await inspect(content)
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None
    except GateRejected as exc:
        if exc.reason == GateReason.POLICY_BLOCKED and scope.source in {
            "agent_api",
            "workflow",
            "webhook",
        }:
            raise AppError(
                "guardrail_blocked", "가드레일 정책에 따라 실행을 멈췄습니다.", 422
            ) from exc
        raise
    counts = tuple(sorted((key, min(value, MAX_OBSERVED_COUNT)) for key, value in observed.items()))
    return result, _proof(
        scope,
        result,
        policy.version,
        "allowed" if result == value else "redacted",
        "complete",
        policy.detector_version,
        policy,
        counts,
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
            proof.observed_counts,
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


def canonical_runtime_uuid(text: str) -> bool:
    try:
        value = UUID(text)
    except ValueError:
        return False
    return str(value) == text and value.version in (4, 5, 6, 7)


def server_random_uuid(text: str) -> bool:
    """Versions 4, 6 and 7 carry server randomness and clock bits, never a client-chosen name.

    LangChain's ``lc_<uuid4>`` for a message built without an id counts as its UUID.
    """
    ident = without_auto_prefix(text)
    return canonical_runtime_uuid(ident) and UUID(ident).version != 5


_APPROVAL_ID_COLLISIONS: Final = frozenset(
    {
        ("kr", "BUSINESS_REG"),
        ("kr", "CORP_REG"),
        ("kr", "PHONE"),
        ("kr", "PNU"),
        ("kr", "FRN"),
        ("kr", "RRN"),
        ("common", "CARD"),
    }
)
_SERVER_UUID_COLLISIONS: Final = frozenset(
    {("kr", "POSTAL_CODE"), ("kr", "PHONE"), ("kr", "BUSINESS_REG"), ("common", "CARD")}
)


def _random_run_uuid(text: str) -> bool:
    """A random run ID may look like a short number; a long digit run may be typed in."""
    return (
        canonical_runtime_uuid(text)
        and UUID(text).version in (4, 7)
        and re.search(r"[0-9]{10}", text.replace("-", "")) is None
    )


def _own_chat(policy: GatePolicy) -> str | None:
    """The random ID of the chat that this process runs, or that ``policy`` shows."""
    from langchain_core.runnables.config import ensure_config

    from app.chat_recovery.fence import current_run_fence
    from app.tenancy.checkpoint_audit import run_configurable

    fence = current_run_fence()
    if fence is None:
        chat = policy.own_chat
    else:
        chat = fence.conversation_id
        expected = run_configurable(str(chat), fence.run_id, policy.tenant_id)
        actual = ensure_config().get("configurable") or expected
        if (
            fence.generation <= 0
            or fence.tenant.tenant_id != policy.tenant_id
            or any(actual.get(key) != value for key, value in expected.items())
        ):
            return None
    return str(chat) if chat is not None and chat.version == 4 else None


def _earlier_rule_spans(text: str, chat: str) -> list[tuple[int, int]]:
    """The chat's folder in the file rules of a run prepared before the last update."""
    from app.agent_runtime.runtime.prompts import _artifact_file_instruction_prompt

    template = _artifact_file_instruction_prompt(chat)
    if text.count(template) != 1:
        return []
    base = text.index(template)
    end = base + len(template)
    if (base and text[base - 1] != "\n") or (end < len(text) and text[end] != "\n"):
        return []
    return [
        (base + path.start(1), base + path.end(1))
        for path in re.finditer(rf"/conversations/({re.escape(chat)})/", template)
    ]


_LISTED_SKILLS: Final = (
    r"^(?:\*\*[^`\n]+ Skills\*\*: |  -> Read )"
    r"`/runtime/({chat})/(?:agents/[A-Za-z0-9_.-]+/)?skills/[^`\n]*`"
)
"""The lines that Deep Agents writes about the skills of a run."""


def _own_chat_spans(policy: GatePolicy, text: str, *, system: bool) -> list[tuple[int, int]]:
    """Where the chat's own ID stands, with the short ID of a helper of this run in its folder.

    In the ``system`` only the lines that Moldy writes count: the rest of it is other text.
    """
    from app.chat_recovery.fence import current_run_fence

    chat = _own_chat(policy)
    if chat is None or chat not in text:
        return []
    fence = current_run_fence()
    helpers = {name for name, _agent in fence.child_paths} if fence else set()
    known = None
    if system:
        from app.agent_runtime.runtime.instructions import chat_id_spans

        listed = re.finditer(_LISTED_SKILLS.format(chat=chat), text, re.M)
        known = {
            *chat_id_spans(text, chat),
            *_earlier_rule_spans(text, chat),
            *(line.span(1) for line in listed),
        }
    spans = []
    for path in re.finditer(
        rf"(?<![0-9A-Za-z-])({chat})(?![0-9A-Za-z-])(?:/agents/agent_([0-9a-f]{{8}})(?=/))?", text
    ):
        if known is None or path.span(1) in known:
            spans.append(path.span(1))
            if f"root/agent_{path[2]}" in helpers:
                spans.append(path.span(2))
    return spans


def _legacy_postal(text: str, finding: Finding) -> bool:
    return (
        finding.pack == "kr"
        and finding.entity == "POSTAL_CODE"
        and 0 <= finding.score <= 0.85
        and re.fullmatch(r"[0-9]{3}-[0-9]{3}", text[finding.start : finding.end]) is not None
    )


def _server_number(text: str, finding: Finding) -> bool:
    return (finding.pack, finding.entity) in _SERVER_UUID_COLLISIONS and re.fullmatch(
        r"[0-9]+(?:-[0-9]+)*", text[finding.start : finding.end]
    ) is not None


def _runtime_postal_collision(text: str, finding: Finding) -> bool:
    """A local legacy postal code can coincide with a canonical UUID group separator."""
    if not _legacy_postal(text, finding):
        return False
    for prefix in ("lc_run--", "lc_", "chatcmpl-", "model:", "tools:", ""):
        if text.startswith(prefix):
            break
    candidate = text[len(prefix) :]
    if prefix == "lc_run--":
        candidate = re.sub(r"-[0-9]{1,3}$", "", candidate)
    if finding.start + 3 - len(prefix) not in (8, 13, 18, 23):
        return False
    if prefix in ("model:", "tools:"):
        return bool(re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", candidate))
    return canonical_runtime_uuid(candidate)


def _scoped_uuid_numeric_collision(text: str, finding: Finding) -> bool:
    return (
        finding.pack == "kr_model"
        and finding.entity in {"ACCOUNT", "PHONE", "POSTAL_CODE"}
        and re.fullmatch(r"[0-9]{1,8}(?:-[0-9]{1,12}){1,4}", text[finding.start : finding.end])
        is not None
    )


def is_private_egress_identifier(value: str) -> bool:
    return (
        contains_internal_offload_marker(value)
        or redact_protocol_data("messages", value, redact_memory=False) != value
    )


@dataclass(slots=True)
class _LocalScans:
    tenant_id: UUID
    clean: set[tuple[GatePolicy, tuple[str, ...], bytes]] = field(default_factory=set, repr=False)
    active: bool = True


_scans: ContextVar[_LocalScans | None] = ContextVar("web_history_scans", default=None)


@contextmanager
def local_scan_scope(tenant_id: UUID) -> Iterator[None]:
    """Keep only digests of clean local scans for one actor's protected worker invocation."""
    scope = _LocalScans(tenant_id)
    token = _scans.set(scope)
    try:
        yield
    finally:
        scope.active = False
        scope.clean.clear()
        _scans.reset(token)


async def _local_findings(policy: GatePolicy, text: str, packs: set[str]) -> list[Finding]:
    names = sorted(packs - {"kr_model"})
    scope = _scans.get()
    key = None
    if (
        scope is not None
        and scope.active
        and policy.tenant_id == scope.tenant_id
        and policy.surface == "web_chat"
        and policy.mode == "enforce"
        and policy.prohibit_original
        and policy.required_detector == "common"
    ):
        key = (saved_content_policy(policy), tuple(names), hashlib.sha256(text.encode()).digest())
        if key in scope.clean:
            await asyncio.sleep(0)
            if scope.active:
                return []
    found = await asyncio.to_thread(detect, text, names)
    if policy.surface != "room_text" and ("표식" in text or "용" in text):
        found.extend(
            Finding("PERSON", match.start(1), match.end(1), 1.0, "kr")
            for match in _NOUN_AS_NAME.finditer(text)
        )
    if policy.surface == "web_chat":
        found.extend(declared_names(text))
    if (
        not found
        and key is not None
        and scope is not None
        and scope.active
        and len(scope.clean) < _MAX_CLEAN_SCANS
    ):
        scope.clean.add(key)
    return found


async def inspect_with_observations(
    policy: GatePolicy,
    text: str,
    *,
    identifier: bool | Literal["runtime", "server", "scoped"] | ApprovalIssuance = False,
    direction: Direction = "ingress",
    source_id: str | None = None,
    model_system: bool = False,
    own_chat: bool = False,
) -> tuple[str, tuple[tuple[str, int], ...]]:
    """``own_chat``: the app or the model wrote this ingress text, so the chat's own ID in it is a
    file path. Everything that leaves is such text, or a question that was checked before.
    """
    if policy.mode == "off":
        return text, ()
    minimums = [rule for rule in policy.minimums if rule.direction == direction]
    if not policy.supports_inspection(direction):
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
    active_packs = policy.active_detector_packs()
    packs = active_packs.union(*(rule.packs for rule in minimums))
    if identifier and any(unicodedata.category(c) in {"Cc", "Cs"} for c in text):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    try:
        size = len(text.encode())
    except UnicodeEncodeError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    if size > MAX_QUEUE_INPUT_BYTES:
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    if identifier and direction == "egress" and is_private_egress_identifier(text):
        raise GateRejected(GateReason.POLICY_BLOCKED)
    if identifier in ("server", "scoped") and server_random_uuid(text):
        return text, ()
    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            found = await _local_findings(policy, text, packs)
            if policy.required_detector == "kr_model":
                found.extend(await required_findings(text, policy.detector_version))
            if any(
                not 0 <= finding.start < finding.end <= len(text) or finding.pack not in packs
                for finding in found
            ):
                raise GateRejected(GateReason.DETECTOR_UNAVAILABLE)
            contextual_names = not identifier and uses_contextual_name_rules(
                policy.detector_version
            )
            allow_contextual_nouns = policy.surface != "room_text" and policy.action == "redact"

            document_request = policy.surface == "web_chat" and all(f.document_noun for f in found)

            def possible_non_name(finding: Finding) -> bool:
                if policy.surface == "web_chat" and (
                    finding.web_conditional or (len(found) == 1 and finding.single_work_term)
                ):
                    return True
                if finding.possible_non_name or in_shipped_guide(text, finding):
                    return True
                return allow_contextual_nouns and (
                    finding.contextual_noun
                    or document_request
                    or (policy.surface == "web_chat" and finding.web_contextual_noun)
                )

            corroborated_names = {
                text[f.start : f.end]
                for f in found
                if f.entity == "PERSON" and not possible_non_name(f)
            }
            overrides = dict(policy.entity_actions)
            redactions: list[Finding] = []
            observed: set[tuple[str, int, int]] = set()
            server_bound = identifier in ("server", "scoped") and canonical_runtime_uuid(text)
            own_spans = (
                _own_chat_spans(policy, text, system=model_system)
                if (own_chat or model_system or direction == "egress")
                and source_id is None
                and not identifier
                and policy.surface == "web_chat"
                and policy.mode == "enforce"
                and any(_server_number(text, hit) for hit in found)
                else ()
            )
            approved_call = (
                isinstance(identifier, ApprovalIssuance)
                and policy.surface == "web_chat"
                and direction == "egress"
                and policy.mode == "enforce"
                and policy.tenant_id == identifier.tenant_id
                and policy.action == "redact"
                and identifier.decision.tool_call_id == text
            )
            for finding in found:
                required = [
                    rule.action
                    for rule in minimums
                    if matches_pack(rule.packs, finding.pack)
                    and (rule.entities is None or finding.entity in rule.entities)
                ]
                if "block" in required:
                    raise GateRejected(GateReason.POLICY_BLOCKED)
                if not required and (
                    finding.pack not in active_packs
                    or (
                        contextual_names
                        and possible_non_name(finding)
                        and finding.entity not in overrides
                        and text[finding.start : finding.end] not in corroborated_names
                    )
                    or (
                        finding.entity not in overrides
                        and any(
                            start <= finding.start and finding.end <= end
                            for start, end in own_spans
                        )
                        and _server_number(text, finding)
                    )
                    or (identifier == "runtime" and _runtime_postal_collision(text, finding))
                    or (server_bound and (finding.pack, finding.entity) in _SERVER_UUID_COLLISIONS)
                    or (
                        approved_call
                        and finding.entity not in overrides
                        and (finding.pack, finding.entity) in _APPROVAL_ID_COLLISIONS
                        and finding.start >= len("tool-")
                        and text[finding.start : finding.end].isdigit()
                    )
                    or (
                        server_bound
                        and identifier == "scoped"
                        and overrides.get(finding.entity, policy.action) != "block"
                        and _scoped_uuid_numeric_collision(text, finding)
                    )
                ):
                    continue
                action = overrides.get(finding.entity, policy.action)
                if policy.mode == "enforce" and (action == "block" or identifier):
                    raise GateRejected(GateReason.POLICY_BLOCKED)
                if required or (policy.mode == "enforce" and action == "redact"):
                    if identifier:
                        raise GateRejected(GateReason.POLICY_BLOCKED)
                    redactions.append(finding)
                elif finding.entity in PII_ENTITIES:
                    observed.add((finding.entity, finding.start, finding.end))
            counts = Counter(entity for entity, _, _ in observed)
            totals = tuple(
                sorted((key, min(count, MAX_OBSERVED_COUNT)) for key, count in counts.items())
            )
            applied = apply(text, redactions, _REDACT_RULES, "input", b"") if redactions else None
            safe = applied.text if applied else text
            if source_id and applied:
                from app.conversation_gate.tool_tickets import issue

                safe = issue(policy, source_id, text, applied)
            return safe, totals
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None
    except GateRejected:
        raise
    except Exception:
        raise GateRejected(GateReason.DETECTOR_UNAVAILABLE) from None


async def inspect_text(
    policy: GatePolicy,
    text: str,
    *,
    identifier: bool | Literal["runtime", "server", "scoped"] = False,
    direction: Direction = "ingress",
    own_chat: bool = False,
) -> str:
    safe, _ = await inspect_with_observations(
        policy, text, identifier=identifier, direction=direction, own_chat=own_chat
    )
    return safe


async def inspect_model_system(policy: GatePolicy, text: str, *, direction: Direction) -> str:
    safe, _ = await inspect_with_observations(policy, text, direction=direction, model_system=True)
    return safe


async def inspect_public_run_id(
    policy: GatePolicy, run_id: str, *, direction: Direction = "ingress"
) -> None:
    """The receipt service still checks conflicts with physical IDs and command bindings."""
    if (
        not 1 <= len(run_id) <= 200
        or run_id.startswith("mctl1:")
        or any(unicodedata.category(c) in {"Cc", "Cs"} for c in run_id)
    ):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    await _inspect_client_id(policy, run_id, direction)


async def _inspect_client_id(policy: GatePolicy, value: str, direction: Direction) -> None:
    kind: Literal["server"] | bool = "server" if _random_run_uuid(value) else True
    await inspect_text(policy, value, identifier=kind, direction=direction)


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
    attachment_ids: list[str]
    checkpoint_id: str | None
    priority: int
    input_id: str | None


class _TextSteer(_StrictFields):
    client_request_id: str
    run_id: str
    text: str = Field(min_length=1, max_length=12000)
    queue_if_completed: bool
    check_current_policy: Literal[True]
    attachment_ids: list[str] = Field(max_length=0)
    resources: None
    queued_extras: None
    change_binding: str = Field(pattern=r"^[a-f0-9]{64}$")


async def _admit_steer(
    policy: GatePolicy, scope: GateScope, value: dict[str, JsonValue]
) -> tuple[dict[str, JsonValue], Admitted]:
    try:
        post = _TextSteer.model_validate(value)
        if (
            str(UUID(post.client_request_id)) != post.client_request_id
            or str(UUID(post.run_id)) != post.run_id
            or post.text.strip() != post.text
            or "\x00" in post.text
        ):
            raise ValueError
    except (ValidationError, ValueError):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    safe, observed = await inspect_with_observations(policy, post.text)
    if len(safe) > 12000 or not safe.strip():
        raise GateRejected(GateReason.LIMIT_EXCEEDED)
    result = {**value, "text": safe}
    return result, _proof(
        scope,
        result,
        policy.version,
        "allowed" if safe == post.text else "redacted",
        "complete",
        policy.detector_version,
        policy,
        observed,
    )


RESULT_NOTICE = "맡긴 일이 끝났습니다. 확인된 결과만 간단히 정리하세요."


async def admit_result_notice(
    policy: GatePolicy, scope: GateScope, value: dict[str, JsonValue]
) -> Admitted:
    """Only the canonical server notice can cross this boundary, never a child response."""
    sender = value.get("sender")
    if (
        policy.tenant_id != scope.tenant_id
        or scope.path != "web_ingress"
        or scope.purpose != "inbox"
        or scope.source != "subagent_result"
        or not isinstance(sender, dict)
        or set(sender) != {"task_id", "conversation_id", "run_id"}
        or not all(isinstance(key, str) and canonical_runtime_uuid(key) for key in sender.values())
        or value
        != {
            "text": RESULT_NOTICE,
            "delivery_key": f"{sender['task_id']}:{sender['run_id']}:success",
            "details": {
                "task-id": sender["task_id"],
                "status": "success",
                "agent-name": "subagent",
            },
            "sender": sender,
            "separate_turn": True,
        }
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    if policy.mode == "off":
        return _proof(scope, value, policy.version, "allowed", "not_required", None, policy)
    if policy.surface != "web_chat":
        raise GateRejected(GateReason.INVALID_ADMISSION)
    text, observed = await inspect_with_observations(policy, RESULT_NOTICE)
    if text != RESULT_NOTICE:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    return _proof(
        scope,
        value,
        policy.version,
        "allowed",
        "complete",
        policy.detector_version,
        policy,
        observed,
    )


async def admit(
    policy: GatePolicy,
    scope: GateScope,
    value: dict[str, JsonValue],
    *,
    public_ids: tuple[str, str] | None = None,
    retry_input_id: UUID | None = None,
) -> tuple[dict[str, JsonValue], Admitted]:
    """Inspect one complete ordinary text post, before any execution lock is acquired."""
    if scope.tenant_id != policy.tenant_id:
        raise GateRejected(GateReason.STALE_POLICY)
    if scope.path in ROOM_GATE_PATHS:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    if policy.mode == "off":
        return value, _proof(scope, value, policy.version, "allowed", "not_required", None, policy)
    if scope.purpose == "inbox" and scope.source == "user_steer" and scope.path == "web_ingress":
        return await _admit_steer(policy, scope, value)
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
        payload = value.get("input_payload")
        frozen = None
        if isinstance(payload, dict) and INTERNAL_RESOURCE_CONTEXT_KEY in payload:
            payload = dict(payload)
            frozen = FrozenChatResourceContext.model_validate(
                payload.pop(INTERNAL_RESOURCE_CONTEXT_KEY)
            )
            value = {**value, "input_payload": payload}
        post = _TextPost.model_validate(value)
        if post.attachment_ids or frozen is not None:
            if (
                policy.surface != "web_chat"
                or public_ids is None
                or not policy.matches_ingress_read(policy.version)
            ):
                raise GateRejected(GateReason.UNSUPPORTED_FIELD)
            if any(str(UUID(item)) != item for item in post.attachment_ids):
                raise GateRejected(GateReason.INVALID_ADMISSION)
        if post.input_id is not None:
            UUID(post.input_id)
    except (ValidationError, ValueError, TypeError, RecursionError):
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    message = post.input_payload.messages[0]
    try:
        async with asyncio.timeout(INSPECTION_TIMEOUT_SECONDS):
            if public_ids is not None:
                run_id, public_message_id = public_ids
                request_id = (
                    retry_request_id(retry_input_id) if retry_input_id else web_request_id(run_id)
                )
                if (
                    post.client_request_id != request_id
                    or (retry_input_id is not None and public_message_id != str(retry_input_id))
                    or message.id
                    != start_message_id(
                        scope.conversation_id, run_id, public_message_id, protected=True
                    )
                    or post.input_id != message.id
                ):
                    raise GateRejected(GateReason.INVALID_ADMISSION)
                await inspect_public_run_id(policy, run_id)
                identifiers = (None if retry_input_id else public_message_id, post.checkpoint_id)
            else:
                identifiers = (post.client_request_id, post.checkpoint_id, message.id)
            for identifier in identifiers:
                if identifier is not None:
                    await _inspect_client_id(policy, identifier, "ingress")
            safe, observed = await inspect_with_observations(
                policy,
                message.content,
                source_id=message.id if public_ids and not retry_input_id else None,
            )
            if frozen is not None:
                from app.conversation_gate.web_content import checked_references

                references = await checked_references(policy, frozen)
    except TimeoutError:
        raise GateRejected(GateReason.TIMEOUT) from None
    outcome = "allowed" if message.content == safe else "redacted"
    message.content = safe
    result = post.model_dump(mode="json")
    if frozen is not None:
        result["input_payload"][INTERNAL_RESOURCE_CONTEXT_KEY] = references
        if references != frozen.model_dump(mode="json"):
            outcome = "redacted"
    return result, _proof(
        scope,
        result,
        policy.version,
        outcome,
        "complete",
        policy.detector_version,
        policy,
        observed,
    )


async def admit_queue_change(
    policy: GatePolicy,
    scope: GateScope,
    binding: str,
    input_id: UUID,
    payload: dict[str, JsonValue],
) -> tuple[dict[str, JsonValue], Admitted]:
    """Bind a server-normalized single-message delta to its existing input."""
    if scope.tenant_id != policy.tenant_id or scope.path != "web_ingress" or scope.source != "chat":
        raise GateRejected(GateReason.INVALID_ADMISSION)
    try:
        parsed = _TextInput.model_validate(payload)
    except ValidationError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    message = parsed.messages[0]
    if message.id != str(input_id) or not message.content.strip() or "\x00" in message.content:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD)
    original = message.content
    message.content, observed = await inspect_with_observations(policy, original)
    result = parsed.model_dump(mode="json")
    return result, _proof(
        scope,
        {"change_binding": binding, "input": result},
        policy.version,
        "allowed" if message.content == original else "redacted",
        "complete" if policy.mode != "off" else "not_required",
        policy.detector_version if policy.mode != "off" else None,
        policy,
        observed,
    )
