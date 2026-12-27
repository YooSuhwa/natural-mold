"""Fold committed journal rows into the authorized public event stream for a run."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import meteorjson
from ag_ui.core import BaseEvent, SubagentErrorEvent, SubagentFinishedEvent

from app.agent_runtime.ag_ui_v1 import AgUiV1Projector, ProjectionChildStateUnknown
from app.agent_runtime.ag_ui_v1_issuance import ToolContinuation
from app.approvals.service import approval_actions
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.publication import RecipientPublication
from app.models.conversation_run import RUN_TERMINAL_STATUSES
from app.services.ag_ui_journal import JournalPage
from app.services.ag_ui_read_cursor import CursorKind, CursorPosition, frame_cursor, matches_source
from app.services.ag_ui_read_pending import CurrentReadInterrupts
from app.services.ag_ui_read_target import ReadTarget, snapshot_required


def _prefix_record(
    kind: CursorKind, ordinal: int, index: int, source: str, event: dict[str, Any]
) -> bytes:
    return (
        meteorjson.dumps((kind, ordinal, index, source, event), option=meteorjson.OPT_SORT_KEYS)
        + b"\n"
    )


@dataclass(frozen=True, slots=True)
class CommittedFrame:
    id: str
    event: dict[str, Any]
    ordinal: int
    index: int
    kind: CursorKind
    source_id: str
    generation: str | None
    source_proof: str

    def prefix_record(self) -> bytes:
        return _prefix_record(self.kind, self.ordinal, self.index, self.source_id, self.event)

    def matches(self, cursor: CursorPosition) -> bool:
        return (cursor.kind, cursor.ordinal, cursor.frame) == (
            self.kind,
            self.ordinal,
            self.index,
        ) and matches_source(cursor, source_id=self.source_proof, generation=self.generation)


@dataclass(frozen=True, slots=True)
class FrameBatch:
    frames: list[CommittedFrame]
    more: bool
    terminal: bool


class CommittedProjection:
    def __init__(
        self,
        target: ReadTarget,
        secrets: Iterable[str],
        *,
        task_results: dict[str, str] | None = None,
    ) -> None:
        self._task_results = task_results
        self.scope = target.scope
        self.source_ordinal = 0
        self.generation: str | None = None
        self._projector = AgUiV1Projector(
            thread_id=target.scope.thread_id,
            run_id=target.public_id,
            source_run_id=str(target.run.id) if target.run else None,
            parent_run_id=target.parent_public_id,
            secret_values=secrets,
            child_visibility=target.visibility,
            tool_continuations=target.tool_continuations,
            readable_artifact_versions=target.artifacts,
            readable_widget_bindings=target.widget_bindings,
            defer_terminal=True,
        )
        self.prefix_digest = hashlib.sha256()
        self.frame_count = 0
        policy = target.output_policy
        self._publication = (
            RecipientPublication(
                policy, physical_id=target.scope.physical_run_id, public_id=target.public_id
            )
            if policy is not None and policy.mode != "off"
            else None
        )
        self._policy_snapshot = policy.to_snapshot() if self._publication and policy else None
        self._approval_arguments: dict[str, str] | None = (
            {}
            if policy
            and policy.surface == "web_chat"
            and target.run
            and target.run.status == "interrupted"
            else None
        )
        self._started = False
        self._terminal = False
        self._terminal_witness: str | None = None
        self._waiting_for_final: float | None = None

    @property
    def child_task_handles(self) -> dict[str, str]:
        return self._projector.child_task_handles

    @property
    def interrupted_calls(self) -> tuple[ToolContinuation, ...]:
        if self._terminal_witness != "interrupted":
            return ()
        return self._projector.unresolved_tool_calls

    def approval_arguments(self) -> dict[str, str]:
        if not self._approval_arguments:
            return {}
        return {
            call.public_id: self._approval_arguments[call.public_id]
            for call in self.interrupted_calls
            if call.owner is None and call.public_id in self._approval_arguments
        }

    @property
    def root_issuances(self) -> dict[tuple[str | None, str], str]:
        return self._projector.root_issuances

    def _frame(
        self, payload: dict[str, Any], kind: CursorKind, ordinal: int, index: int, source: str
    ) -> CommittedFrame:
        self.prefix_digest.update(_prefix_record(kind, ordinal, index, source, payload))
        self.frame_count += 1
        proof = self.prefix_digest.hexdigest()
        cursor = frame_cursor(
            self.scope,
            ordinal=ordinal,
            frame=index,
            source_id=proof,
            generation=self.generation,
            kind=kind,
        )
        return CommittedFrame(cursor, payload, ordinal, index, kind, source, self.generation, proof)

    async def _frames(
        self,
        events: Sequence[BaseEvent],
        kind: CursorKind,
        ordinal: int,
        source: str,
        *,
        checked_row: bool = False,
        discard_pending: bool = False,
    ) -> list[CommittedFrame]:
        frames: list[CommittedFrame] = []
        incomplete_children = (
            {
                event.subagent_run_id
                for event in events
                if isinstance(event, SubagentErrorEvent)
                or isinstance(event, SubagentFinishedEvent)
                and event.outcome is not None
                and event.outcome.type == "suspended"
            }
            if self._publication is not None
            else set()
        )
        for event in events:
            payload = event.model_dump(by_alias=True, mode="json", exclude_none=True)
            if self._publication is None:
                frames.append(self._frame(payload, kind, ordinal, len(frames), source))
                continue
            if (
                self._approval_arguments is not None
                and payload["type"] == "TOOL_CALL_ARGS"
                and not payload.get("subagentRunId")
            ):
                self._approval_arguments[payload["toolCallId"]] = payload["delta"]
            if (
                self._task_results is not None
                and self._publication.policy.surface == "web_chat"
                and payload["type"] == "TOOL_CALL_RESULT"
                and not payload.get("subagentRunId")
                and isinstance(payload.get("content"), str)
            ):
                self._task_results[payload["messageId"]] = payload["content"]
            visible = await self._publication.publish(
                payload,
                checked_row=checked_row,
                discard_pending=discard_pending
                or payload.get("subagentRunId") in incomplete_children,
            )
            self._publication.check_pending()
            for item in visible:
                frames.append(self._frame(item, kind, ordinal, len(frames), source))
        return frames

    def _ended_before_start(self, ordinal: int, source: str) -> FrameBatch:
        self._terminal = True
        frame = self._frame(
            {
                "type": "RUN_ERROR",
                "code": "AG_UI_INPUT_UNAVAILABLE",
                "message": "The queued input ended before a run was started.",
            },
            "terminal",
            ordinal,
            0,
            source,
        )
        return FrameBatch([frame], False, True)

    def _finalization_timed_out(self, completed_at: datetime | None) -> bool:
        if self._waiting_for_final is None:
            self._waiting_for_final = time.monotonic()
        age = (
            (datetime.now(UTC) - completed_at.replace(tzinfo=UTC)).total_seconds()
            if completed_at is not None
            else 0
        )
        return max(age, time.monotonic() - self._waiting_for_final) >= 5

    async def fold(
        self,
        target: ReadTarget,
        page: JournalPage | None,
        pending: CurrentReadInterrupts,
    ) -> FrameBatch:
        if self._terminal or self.scope != target.scope:
            raise snapshot_required()
        if target.run is None:
            if target.input_status not in {"canceled", "failed"}:
                return FrameBatch([], False, False)
            return self._ended_before_start(1, str(target.input_id))

        if self._publication:
            self._publication.check_pending()
            if target.run.tenant_id != self._publication.policy.tenant_id:
                raise GateRejected(GateReason.STALE_POLICY)
        pin = None
        if self._policy_snapshot is not None:
            guardrails = (target.run.metadata_json or {}).get("guardrails")
            if (
                isinstance(guardrails, dict)
                and guardrails.get("conversation_gate") == self._policy_snapshot
            ):
                pin = self._policy_snapshot["version"]

        if page is None or page.gap:
            raise snapshot_required()
        if self.generation is not None and self.generation != page.generation:
            raise snapshot_required()
        self.generation = page.generation
        if not self._started and target.run.started_at is None:
            if target.run.status in {"queued", "canceling"}:
                return FrameBatch([], False, False)
            if target.run.status == "canceled" and target.run.worker_instance_id is None:
                return self._ended_before_start(page.high_water + 1, str(target.run.id))

        frames: list[CommittedFrame] = []
        if not self._started:
            self._started = True
            frames.extend(await self._frames(self._projector.start(), "head", 0, "start"))

        for entry in page.entries:
            if entry.ordinal != self.source_ordinal + 1:
                raise snapshot_required()
            output = [frame for event in entry.events for frame in self._projector.project(event)]
            frames.extend(
                await self._frames(
                    output,
                    "event",
                    entry.ordinal,
                    entry.source_id,
                    checked_row=pin is not None and entry.conversation_gate_version == pin,
                )
            )
            self.source_ordinal = entry.ordinal
            if entry.terminal_status is not None:
                self._terminal_witness = entry.terminal_status

        terminal = target.run.status in RUN_TERMINAL_STATUSES and not page.has_more
        if (
            terminal
            and target.run.status == "interrupted"
            and pending.checkpoint_id is not None
            and any(
                slot["id"] not in pending.expires_at and approval_actions(slot["value"]) is not None
                for slot in pending.interrupts
            )
        ):
            terminal = self._finalization_timed_out(target.run.completed_at)
        if terminal and target.run.status == "completed" and self._terminal_witness != "completed":
            if page.trace_status == "streaming":
                terminal = self._finalization_timed_out(target.run.completed_at)
            if terminal:
                raise snapshot_required()
        if terminal:
            try:
                final = self._projector.finish(
                    target.run.status,
                    interrupts=pending.interrupts,
                    error_code=target.run.error_code,
                    passive=not pending.actionable,
                    expires_at=pending.expires_at,
                    legacy_child_ids=pending.legacy_child_ids,
                    child_terminal_statuses=pending.child_terminal_statuses,
                )
            except ProjectionChildStateUnknown:
                raise snapshot_required() from None
            frames.extend(
                await self._frames(
                    final,
                    "terminal",
                    self.source_ordinal + 1,
                    "finish",
                    discard_pending=target.run.status != "completed",
                )
            )
            self._terminal = True
        return FrameBatch(frames, page.has_more, terminal)
