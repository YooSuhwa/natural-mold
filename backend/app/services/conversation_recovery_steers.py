"""Scope steer claims and their public receipts to the chat being recovered."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, cast
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.chat_steer_protocol import uses_steer_channel, valid_stored_steer
from app.agent_runtime.model_input_receipt import text_digest
from app.agent_runtime.protocol_events import StoredProtocolEvent
from app.agent_runtime.recovery_stream import RecoveryOutputStarted
from app.authz.attachment_scope import private_attachment_predicate
from app.authz.org_context import OrgContext
from app.authz.scoping import private_scope_predicate
from app.chat_recovery.identity import ATTACHMENT_LOADER
from app.chat_recovery.steer_delivery import STAGED_UPLOADS
from app.models.conversation_run_steer import ConversationRunSteer
from app.models.message_attachment import MessageAttachment


@dataclass(slots=True)
class RecoverySteers:
    claimed: dict[str, str] = field(default_factory=dict)
    status: dict[str, str] = field(default_factory=dict)
    attachment_refs: dict[str, str] = field(default_factory=dict)
    resumable: set[str] = field(default_factory=set)

    def public_ids(
        self, events: Sequence[dict[str, Any]], conversation_id: UUID, run_id: UUID
    ) -> frozenset[str]:
        published: set[str] = set()
        for raw in events:
            if raw.get("method") != "custom" or not isinstance(raw.get("data"), dict):
                continue
            event = cast(StoredProtocolEvent, raw)
            if not uses_steer_channel(event):
                continue
            required = {"namespace", "id", "upstream_event_id", "thread_id", "run_id"}
            if not required.issubset(raw) or not valid_stored_steer(
                event, conversation_id=conversation_id, run_id=str(run_id)
            ):
                raise RecoveryOutputStarted("Unverified steer event")
            payload = event["data"]["payload"]
            steer_id, phase = payload["steer_id"], payload["status"]
            current = self.status.get(steer_id)
            if current is None or (
                phase != "pending"
                and not (
                    phase == current
                    and phase in {"applied", "held"}
                    and f"{steer_id}:steer:pending" in published
                )
            ):
                raise RecoveryOutputStarted("Unverified steer transition")
            published.add(event["id"])
        return frozenset(published)


async def recovery_steers(
    db: AsyncSession,
    context: OrgContext,
    *,
    run_id: UUID,
    conversation_id: UUID,
    metadata: Mapping[str, Any] | None = None,
) -> RecoverySteers:
    row = ConversationRunSteer
    rows = await db.execute(
        select(row.id, row.status, row.text, row.delivery_started_at, row.attachment_ids)
        .where(
            row.run_id == run_id,
            row.conversation_id == conversation_id,
            private_scope_predicate(row, context),
        )
        .order_by(row.sequence)
    )
    proof = RecoverySteers()
    documents = (metadata or {}).get(STAGED_UPLOADS)
    if (metadata or {}).get(ATTACHMENT_LOADER) != 1 or not isinstance(documents, dict):
        documents = {}
    uploads: set[UUID] = set()
    for steer_id, status, text, claimed_at, attachment_ids in rows:
        if (
            status not in {"pending", "held", "applied"}
            or (status == "applied" and claimed_at is None)
            or (status == "held" and claimed_at is not None)
        ):
            raise RecoveryOutputStarted("Steer requires reconciliation")
        key = str(steer_id)
        proof.status[key] = status
        if claimed_at is not None:
            proof.claimed[key] = text_digest(text)
            document = documents.get(key)
            if document is None:
                continue
            if (
                not isinstance(document, dict)
                or document.get("uploads") != attachment_ids
                or type(document.get("dispatch_started")) is not bool
            ):
                raise RecoveryOutputStarted("Changed steer upload proof")
            if attachment_ids:
                digest = document.get("refs")
                if not isinstance(digest, str) or len(digest) != 64:
                    raise RecoveryOutputStarted("Unknown steer upload references")
                proof.attachment_refs[key] = digest
                try:
                    uploads.update(UUID(item) for item in attachment_ids)
                except (TypeError, ValueError) as exc:
                    raise RecoveryOutputStarted("Unknown steer upload identity") from exc
            if status == "pending" and not document["dispatch_started"]:
                proof.resumable.add(key)
    if uploads:
        visible = set(
            await db.scalars(
                select(MessageAttachment.id).where(
                    MessageAttachment.id.in_(uploads),
                    MessageAttachment.conversation_id == conversation_id,
                    private_attachment_predicate(context),
                )
            )
        )
        if visible != uploads:
            raise RecoveryOutputStarted("Steer upload authority changed")
    return proof
