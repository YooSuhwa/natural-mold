"""Guardrail records: detection rows, block audits and Langfuse spans (plan §3.5).

* ``guardrail_events``: one row per check, stage, rule, entity and action with a count and
  the company-keyed value digests. Never the text or the value.
* Audit: a ``guardrail.block`` event per check that blocked (plan §3.5: blocks and approval
  switches are audited; masking and warnings are detection records only).
* Langfuse: a ``guardrail`` observation per check on the run's trace, with its duration.

Writes are best effort and batched per hook: a record that cannot be written is logged and
never fails the run.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import time
import uuid
from collections import Counter
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import TenantScoped, tenant_session
from app.guardrails.actions import Applied
from app.guardrails.rules import RuleSet, Stage
from app.models.audit_event import AuditEvent
from app.models.conversation import Conversation
from app.models.guardrail_event import GuardrailEvent
from app.services import audit_service

logger = logging.getLogger(__name__)

_MAX_DIGESTS = 20
_AUDIT_FIELDS = ("template", "template_version", "stage", "entity")


@dataclass(frozen=True, slots=True)
class RunScope:
    """Where a run's records go; ``org_context`` None means nothing is written."""

    org_context: TenantScoped | None
    conversation_id: uuid.UUID | None = None
    agent_id: uuid.UUID | None = None
    run_id: str | None = None


def parse_uuid(value: str | None) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value)) if value else None
    except ValueError:
        return None


def value_digest(key: bytes, entity: str, value: str) -> str:
    return hmac.new(key, f"{entity}\x00{value}".encode(), hashlib.sha256).hexdigest()[:16]


@dataclass
class EventLog:
    scope: RunScope
    rows: list[dict[str, Any]] = field(default_factory=list)

    def add(
        self,
        rules: RuleSet,
        stage: Stage,
        texts: Sequence[str],
        results: Sequence[Applied],
        key: bytes,
        message_ids: Sequence[str | None] | None = None,
    ) -> None:
        counts: Counter[tuple[str, str, str, str]] = Counter()
        digests: dict[tuple[str, str, str, str], list[str]] = {}
        for index, (text, result) in enumerate(zip(texts, results, strict=True)):
            for d in result.decisions:
                message_id = (
                    message_ids[index] if message_ids is not None and d.action == "block" else None
                )
                group = (d.rule, d.entity, d.action, message_id or "")
                counts[group] += 1
                found = digests.setdefault(group, [])
                digest = value_digest(key, d.entity, text[d.start : d.end])
                if digest not in found and len(found) < _MAX_DIGESTS:
                    found.append(digest)
        for (rule, entity, action, message_id), count in sorted(counts.items()):
            row = {
                "template": rules.template,
                "template_version": rules.version,
                "stage": stage,
                "rule": rule,
                "entity": entity,
                "action": action,
                "count": count,
                "value_digests": digests[(rule, entity, action, message_id)],
            }
            if message_id and self.scope.conversation_id and self.scope.org_context:
                # The detection and audit commit together. Replaying the same checkpoint on
                # another worker cannot create a second audit for the same blocked value.
                identity = [
                    rules.template,
                    rules.version,
                    stage,
                    rule,
                    entity,
                    message_id,
                    sorted(row["value_digests"]),
                ]
                row["id"] = uuid.uuid5(self.scope.conversation_id, json.dumps(identity))
                row["audit_id"] = uuid.uuid5(
                    self.scope.conversation_id,
                    f"guardrail.block:{self.scope.org_context.tenant_id}:{message_id}",
                )
            self.rows.append(row)

    async def flush(self) -> None:
        context = self.scope.org_context
        rows, self.rows = self.rows, []
        if context is None or not rows:
            return
        try:
            async with tenant_session(context) as db:
                conversation_id = self.scope.conversation_id
                if (
                    conversation_id is not None
                    and await db.get(Conversation, conversation_id) is None
                ):
                    conversation_id = None  # an API or trigger thread id, not a conversation row
                for row in rows:
                    audit_id = row.pop("audit_id", None)
                    values = dict(
                        row,
                        tenant_id=context.tenant_id,
                        conversation_id=conversation_id,
                        agent_id=self.scope.agent_id,
                        run_id=self.scope.run_id,
                    )
                    if "id" in row:
                        inserted = await db.scalar(
                            insert(GuardrailEvent)
                            .values(**values)
                            .on_conflict_do_nothing(index_elements=[GuardrailEvent.id])
                            .returning(GuardrailEvent.id)
                        )
                        if inserted is None:
                            continue
                    else:
                        db.add(GuardrailEvent(**values))
                    if row["action"] != "block":
                        continue
                    await _record_block(
                        db,
                        audit_id,
                        actor_type="system",
                        action="guardrail.block",
                        target_type="conversation",
                        target_id=conversation_id,
                        outcome="denied",
                        reason_code=row["rule"],
                        run_id=self.scope.run_id,
                        tenant_id=context.tenant_id,
                        metadata={k: row[k] for k in _AUDIT_FIELDS},
                    )
                await db.commit()
        except Exception:  # noqa: BLE001 - records never fail the run
            logger.warning("guardrail records not written (%d rows)", len(rows), exc_info=True)


async def _record_block(db: AsyncSession, audit_id: uuid.UUID | None, **values: Any) -> None:
    """Keep each detection row, with one audit entry for the graph message across workers."""
    if audit_id is None:
        await audit_service.record_event(db, **values)
        return
    if await db.get(AuditEvent, audit_id) is not None:
        return
    try:
        async with db.begin_nested():
            audit = await audit_service.record_event(db, **values)
            audit.id = audit_id
            await db.flush()
    except IntegrityError:
        if await db.get(AuditEvent, audit_id) is None:
            raise


@contextmanager
def trace(run_id: str | None, stage: Stage, template: str) -> Iterator[dict[str, Any]]:
    """A ``guardrail`` observation on the run's trace; yields a dict the caller fills."""
    from app.observability import langfuse
    from app.observability.langfuse_context import without_exception_details

    summary: dict[str, Any] = {"stage": stage, "template": template}
    started = time.perf_counter()
    span_cm = None
    if run_id is not None and langfuse.is_langfuse_enabled():
        try:
            client = langfuse._get_langfuse_client()  # noqa: SLF001 - same package's client cache
            span_cm = client.start_as_current_observation(
                as_type="guardrail",
                name=f"guardrail.{stage}",
                trace_context={"trace_id": langfuse._trace_id_for_run(client, run_id)},  # noqa: SLF001
            )
        except Exception:  # noqa: BLE001 - tracing never fails the run
            logger.debug("guardrail span not started", exc_info=True)
    if span_cm is None:
        yield summary
        return
    with without_exception_details(span_cm) as span:
        yield summary
        summary["duration_ms"] = round((time.perf_counter() - started) * 1000, 1)
        try:
            span.update(metadata=summary)
        except Exception:  # noqa: BLE001
            logger.debug("guardrail span not updated", exc_info=True)
