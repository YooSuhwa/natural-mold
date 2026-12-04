"""Inspect a complete Room text field before a command can write it."""

from __future__ import annotations

import hmac
import re
import secrets
from dataclasses import dataclass, field
from typing import Final, Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.authz.execution_lock_cursor import LockClass
from app.authz.execution_transaction_tracker import current_state
from app.authz.organization_execution_proof import live_proof
from app.conversation_gate.admission_versions import recheck_policy_dependencies
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.ingress import inspect_with_observations
from app.conversation_gate.policy import (
    GatePolicy,
    product_path_integrated,
    read_room_publication_policy,
)
from app.models.organization import Tenant
from app.models.room import Room, RoomMemberPeriod
from app.models.room_work import RoomMessage
from app.services.ag_ui_request_digest import (
    SHA256_VERSION,
    ReceiptDigests,
    ag_ui_request_digest,
    receipt_digests,
)
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES
from app.services.tenants.versioning import etag

_PROOF_KEY: Final = secrets.token_bytes(32)
FollowupPlacement = Literal["queued", "next_attempt", "running", "held"]


def room_text_commands_available() -> bool:
    return product_path_integrated("room_ingress") and product_path_integrated("room_output")


async def read_room_text_policy(db: AsyncSession, tenant_id: UUID) -> GatePolicy:
    if not room_text_commands_available():
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    return await read_room_publication_policy(db, tenant_id)


@dataclass(frozen=True, slots=True, kw_only=True)
class RoomTextScope:
    tenant_id: UUID
    org_id: UUID
    room_id: UUID
    actor_user_id: UUID
    member_period_id: UUID
    command_id: UUID
    command_digest: str = field(repr=False)
    operation: Literal["post", "edit", "instructions", "name", "purpose", "answer", "followup"]
    target_id: UUID
    target_version: int
    audience: Literal["room", "requester"]
    thread_id: UUID | None = None
    target_agent_ids: tuple[UUID, ...] = ()
    mentioned_user_ids: tuple[UUID, ...] = ()
    reply_to_message_id: UUID | None = None
    reply_to_result_id: UUID | None = None
    request_id: UUID | None = None
    task_id: UUID | None = None
    assignment_id: UUID | None = None
    attempt_no: int | None = None
    interrupt_id: str | None = field(default=None, repr=False)
    instruction_file_version_ids: tuple[UUID, ...] = ()
    followup_placement: FollowupPlacement | None = None
    followup_target_digest: str | None = field(default=None, repr=False)
    followup_sequence: int | None = None

    def __post_init__(self) -> None:
        if (
            self.operation
            not in {"post", "edit", "instructions", "name", "purpose", "answer", "followup"}
            or self.audience not in {"room", "requester"}
            or not isinstance(self.command_digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", self.command_digest)
            or type(self.target_version) is not int
            or self.target_version < 1
            or self.target_agent_ids != tuple(sorted(set(self.target_agent_ids)))
            or self.mentioned_user_ids != tuple(sorted(set(self.mentioned_user_ids)))
            or (self.reply_to_message_id is not None and self.reply_to_result_id is not None)
            or len(self.instruction_file_version_ids) > 16
            or self.instruction_file_version_ids
            != tuple(sorted(set(self.instruction_file_version_ids)))
            or (self.instruction_file_version_ids and self.operation != "instructions")
            or not self._valid_command_fields()
        ):
            raise GateRejected(GateReason.INVALID_ADMISSION)

    def _valid_command_fields(self) -> bool:
        followup = (
            self.task_id,
            self.attempt_no,
            self.followup_placement,
            self.followup_target_digest,
            self.followup_sequence,
        )
        if self.operation not in {"answer", "followup"}:
            if any(
                value is not None
                for value in (*followup, self.request_id, self.assignment_id, self.interrupt_id)
            ):
                return False
            return self.operation in {"post", "edit"} or not (
                self.target_agent_ids
                or self.mentioned_user_ids
                or self.reply_to_message_id
                or self.reply_to_result_id
            )
        if (
            self.audience != "requester"
            or self.request_id is None
            or self.assignment_id is None
            or self.mentioned_user_ids
            or self.reply_to_message_id is not None
            or self.reply_to_result_id is not None
        ):
            return False
        if self.operation == "answer":
            return (
                all(value is None for value in followup)
                and self.thread_id is None
                and not self.target_agent_ids
                and isinstance(self.interrupt_id, str)
                and 1 <= len(self.interrupt_id) <= 200
                and self.interrupt_id.isprintable()
            )
        if not (
            self.task_id is not None
            and self.thread_id is not None
            and self.interrupt_id is None
            and len(self.target_agent_ids) == 1
            and type(self.attempt_no) is int
            and self.attempt_no > 0
            and self.target_version == 1
            and type(self.followup_sequence) is int
            and self.followup_sequence > 0
        ):
            return False
        if self.followup_placement in {"running", "held"}:
            return (
                isinstance(self.followup_target_digest, str)
                and re.fullmatch(r"[0-9a-f]{64}", self.followup_target_digest) is not None
            )
        return (
            self.followup_placement in {"queued", "next_attempt"}
            and self.followup_target_digest is None
        )

    def fields(self) -> dict[str, object]:
        fields: dict[str, object] = {
            "purpose": "room.text.admission.v1",
            "path": "room_ingress",
            "tenant": str(self.tenant_id),
            "org": str(self.org_id),
            "room": str(self.room_id),
            "actor": str(self.actor_user_id),
            "period": str(self.member_period_id),
            "command": str(self.command_id),
            "command_digest": self.command_digest,
            "operation": self.operation,
            "field": "body" if self.operation in {"post", "edit"} else self.operation,
            "target": str(self.target_id),
            "version": self.target_version,
            "audience": self.audience,
            "thread": str(self.thread_id) if self.thread_id is not None else None,
            "agents": [str(agent) for agent in self.target_agent_ids],
            "members": [str(user) for user in self.mentioned_user_ids],
            "reply_message": str(self.reply_to_message_id) if self.reply_to_message_id else None,
            "reply_result": str(self.reply_to_result_id) if self.reply_to_result_id else None,
        }
        if self.operation in {"answer", "followup"}:
            fields.update(request=str(self.request_id), assignment=str(self.assignment_id))
            if self.operation == "followup":
                fields.update(
                    task=str(self.task_id),
                    attempt=self.attempt_no,
                    placement=self.followup_placement,
                    source=self.followup_target_digest,
                    sequence=self.followup_sequence,
                )
            else:
                fields["interrupt"] = self.interrupt_id
        if self.instruction_file_version_ids:
            fields["instruction_files"] = [str(item) for item in self.instruction_file_version_ids]
        return fields


@dataclass(frozen=True, slots=True)
class AdmittedRoomText:
    scope: RoomTextScope
    policy: GatePolicy
    text: str = field(repr=False)
    observed_counts: tuple[tuple[str, int], ...]
    signature: bytes = field(repr=False)


def _seal(
    scope: RoomTextScope, policy: GatePolicy, text: str, counts: tuple[tuple[str, int], ...]
) -> bytes:
    digest = ag_ui_request_digest(
        {**scope.fields(), "policy": policy.version, "text": text, "observed": dict(counts)}
    )
    return hmac.digest(_PROOF_KEY, bytes.fromhex(digest), "sha256")


async def require_room_text_workers() -> None:
    await require_room_control_workers()


async def require_room_control_workers() -> None:
    """Check fleet compatibility before acquiring a command connection or room lock."""
    from app.conversation_runs.site import require_room_control_capable_workers
    from app.services.conversation_run_queue_worker import _session_factory

    await require_room_control_capable_workers(_session_factory())


async def inspect_room_text(
    scope: RoomTextScope, policy: GatePolicy, text: str
) -> AdmittedRoomText:
    if not room_text_commands_available():
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    if (
        policy.surface != "room_text"
        or policy.tenant_id != scope.tenant_id
        or not policy.matches_ingress_read(policy.version)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    try:
        if not isinstance(text, str) or not text.strip() or "\0" in text:
            raise GateRejected(GateReason.UNSUPPORTED_FIELD)
        if len(text.encode()) > MAX_QUEUE_INPUT_BYTES:
            raise GateRejected(GateReason.LIMIT_EXCEEDED)
    except UnicodeEncodeError:
        raise GateRejected(GateReason.UNSUPPORTED_FIELD) from None
    if scope.operation == "post" and scope.target_agent_ids:
        await require_room_text_workers()
    safe, counts = await inspect_with_observations(policy, text)
    return AdmittedRoomText(scope, policy, safe, counts, _seal(scope, policy, safe, counts))


def _validated(scope: RoomTextScope, proof: AdmittedRoomText) -> None:
    if (
        not isinstance(proof, AdmittedRoomText)
        or proof.scope != scope
        or not proof.policy.matches_ingress_read(proof.policy.version)
        or not hmac.compare_digest(
            proof.signature, _seal(scope, proof.policy, proof.text, proof.observed_counts)
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)


async def recheck_room_policy(db: AsyncSession, tenant_id: UUID, policy: GatePolicy) -> None:
    state = current_state(db)
    execution = live_proof(db)
    cursor = (
        execution.cursor
        if execution
        else state.room_command[2]
        if state and state.room_command
        else None
    )
    tenant = cursor.held_row(LockClass.TENANT, tenant_id) if cursor else None
    if (
        not isinstance(tenant, Tenant)
        or policy.tenant_id != tenant_id
        or policy.surface != "room_text"
        or not policy.matches_ingress_read(policy.version)
        or policy.tenant_etag != etag(tenant.updated_at)
    ):
        raise GateRejected(GateReason.STALE_POLICY)
    await recheck_policy_dependencies(db, policy)


async def admitted_room_text(
    db: AsyncSession, scope: RoomTextScope, proof: AdmittedRoomText
) -> str:
    if not room_text_commands_available():
        raise GateRejected(GateReason.ROLLOUT_PAUSED)
    _validated(scope, proof)
    state = current_state(db)
    if not state or not state.room_command:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    actor, room_id, cursor = state.room_command
    room = cursor.held_row(LockClass.ROOM, room_id)
    if (
        not isinstance(room, Room)
        or room_id != scope.room_id
        or (actor.tenant_id, actor.org_id, actor.user_id)
        != (scope.tenant_id, scope.org_id, scope.actor_user_id)
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    # Command authorization checks the active grant under this same lock. Bind its
    # exact period as well, including a revoke/rejoin of the same account.
    from app.authz.conversation_agent_checks import current_authz
    from app.authz.room_access import rooms_multiplayer
    from app.authz.room_work_provenance_scope import room_execution_period

    live_period = await db.scalar(
        room_execution_period(actor, room_id, multiplayer=rooms_multiplayer(current_authz()))
        .where(RoomMemberPeriod.id == scope.member_period_id)
        .with_for_update(read=True)
    )
    if live_period is None:
        raise GateRejected(GateReason.INVALID_ADMISSION)
    await recheck_room_policy(db, scope.tenant_id, proof.policy)
    return proof.text


def _room_text_digests(
    scope: RoomTextScope, text: str, policy_version: str, semantic_digest: str, detector: str
) -> ReceiptDigests:
    """Durable keyed proof for workers. Previous configured keys also verify after rotation."""
    canonical = ag_ui_request_digest(
        {
            **scope.fields(),
            "safe_text": text,
            "policy": policy_version,
            "semantics": semantic_digest,
            "detector": detector,
        }
    )
    digests = receipt_digests(scope.tenant_id, canonical, prohibit_original=True)
    return ReceiptDigests(
        digests.new_version, {v: d for v, d in digests.values.items() if v != SHA256_VERSION}
    )


def admitted_room_text_digest(scope: RoomTextScope, proof: AdmittedRoomText) -> str:
    """Issue a durable receipt only for the previously inspected field and its exact scope."""
    from app.conversation_gate.room_delivery import room_policy_semantic_digest

    _validated(scope, proof)
    _, digest = _room_text_digests(
        scope,
        proof.text,
        proof.policy.version,
        room_policy_semantic_digest(proof.policy),
        proof.policy.detector_version,
    ).select(None)
    return digest


def verify_room_text_digest(
    scope: RoomTextScope,
    *,
    text: str,
    policy_version: str,
    semantic_digest: str,
    detector: str,
    digest: str,
) -> None:
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    candidates = _room_text_digests(scope, text, policy_version, semantic_digest, detector)
    if not candidates.values:
        raise GateRejected(GateReason.DIGEST_KEY_UNAVAILABLE)
    if not any(hmac.compare_digest(value, digest) for value in candidates.values.values()):
        raise GateRejected(GateReason.INVALID_ADMISSION)


def bind_room_message(message: RoomMessage, scope: RoomTextScope, proof: AdmittedRoomText) -> None:
    """Populate the durable post pins on the exact message before its first flush."""
    from app.conversation_gate.room_delivery import room_policy_semantic_digest

    _validated(scope, proof)
    if (
        scope.operation != "post"
        or scope.target_version != 1
        or scope.audience != "room"
        or (
            scope.target_id,
            scope.thread_id,
            scope.reply_to_message_id,
            scope.reply_to_result_id,
            scope.tenant_id,
            scope.org_id,
            scope.room_id,
            scope.actor_user_id,
            scope.member_period_id,
            str(scope.command_id),
            proof.text,
            [str(agent) for agent in scope.target_agent_ids],
        )
        != (
            message.id,
            message.thread_id,
            message.reply_to_message_id,
            message.reply_to_result_id,
            message.tenant_id,
            message.org_id,
            message.room_id,
            message.author_user_id,
            message.member_period_id,
            message.client_request_id,
            message.body,
            message.target_agent_ids,
        )
    ):
        raise GateRejected(GateReason.INVALID_ADMISSION)
    message.policy_version = proof.policy.version
    message.policy_semantic_digest = room_policy_semantic_digest(proof.policy)
    message.detector_version = proof.policy.detector_version
    message.body_digest = admitted_room_text_digest(scope, proof)


__all__ = [
    "AdmittedRoomText",
    "RoomTextScope",
    "admitted_room_text",
    "bind_room_message",
    "inspect_room_text",
    "read_room_publication_policy",
    "read_room_text_policy",
    "recheck_room_policy",
    "room_text_commands_available",
    "require_room_text_workers",
    "require_room_control_workers",
    "admitted_room_text_digest",
    "verify_room_text_digest",
]
