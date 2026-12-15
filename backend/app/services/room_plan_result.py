"""Prove an answer from a planner-only Room turn against its committed root checkpoint."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from uuid import UUID

from langchain_core.messages import AIMessage, BaseMessage, ToolMessage
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent_runtime.checkpoint_messages import checkpoint_messages, run_checkpoint
from app.agent_runtime.conversation_checkpointer import loaded_conversation_checkpointer
from app.authz.org_context import OrgContext
from app.conversation_gate.decisions import GateRejected
from app.conversation_gate.room_plan import ROOM_PLAN_TOOL, plan_args, valid_plan_receipt
from app.models.conversation import Conversation
from app.models.conversation_run import ConversationRun
from app.services.ag_ui_journal import JournalEntry
from app.services.conversation_run_queue_payload import MAX_QUEUE_INPUT_BYTES


@dataclass(frozen=True, slots=True)
class _Turn:
    ordinal: int
    frame: int
    identity: str
    text: str = field(repr=False)
    call: str | None = None


@dataclass(slots=True)
class PlanTrace:
    """Collect only root assistant text. A tool payload or checkpoint is never the output."""

    plans: list[_Turn] = field(default_factory=list)
    final: _Turn | None = None
    generation: int | None = None
    completed: bool = False
    size: int = 0
    seen: set[str] = field(default_factory=set)

    def accept(self, entry: JournalEntry, policy_version: str) -> bool:
        if self.generation is None:
            self.generation = entry.room_owner_generation
        # The run finalizer can append its own terminal event after the worker lease ends.
        finalizer = (
            entry.room_owner_generation is None
            and entry.terminal_status == "completed"
            and len(entry.events) == 1
            and entry.events[0]["method"] == "lifecycle"
            and entry.events[0]["data"] == {"event": "completed"}
        )
        if (
            entry.conversation_gate_version != policy_version
            or not self.generation
            or (self.generation != entry.room_owner_generation and not finalizer)
        ):
            return False
        for frame, event in enumerate(entry.events):
            method, data = event["method"], event["data"]
            if (
                self.completed
                or event["namespace"]
                or event["checkpoint_ns"]
                or not isinstance(data, dict)
            ):
                return False
            if method == "messages":
                if not self._message(data, entry.ordinal, frame):
                    return False
            elif method == "lifecycle":
                if data.get("event") == "completed":
                    self.completed = True
                elif data.get("event") not in ("started", "running") or self.plans:
                    return False
            elif method == "custom" and data.get("name") == "usage":
                continue
            elif method not in ("values", "updates"):
                return False
        return True

    def _message(self, data: dict, ordinal: int, frame: int) -> bool:
        if data.keys() - {
            "type",
            "id",
            "content",
            "tool_calls",
            "metadata",
            "response_metadata",
            "usage_metadata",
        }:
            return False
        identity, text = data.get("id"), data.get("content")
        if (
            data.get("type") != "ai"
            or not isinstance(identity, str)
            or not 0 < len(identity) <= 200
            or identity in self.seen
            or not isinstance(text, str)
            or len(text) > MAX_QUEUE_INPUT_BYTES
        ):
            return False
        self.seen.add(identity)
        try:
            self.size += len(text.encode())
        except UnicodeEncodeError:
            return False
        if self.size > MAX_QUEUE_INPUT_BYTES:
            return False
        if "tool_calls" not in data:
            # Empty model retries may precede the exact message committed by the graph.
            if not self.plans or (self.final and self.final.text):
                return False
            self.final = _Turn(ordinal, frame, identity, text)
            return True
        calls = data["tool_calls"]
        if self.final or not isinstance(calls, list) or len(calls) != 1:
            return False
        call = calls[0]
        if (
            not isinstance(call, dict)
            or call.keys() != {"id", "name"}
            or call["name"] != ROOM_PLAN_TOOL
        ):
            return False
        key = call["id"]
        if not isinstance(key, str) or not 0 < len(key) <= 200 or key in self.seen:
            return False
        self.seen.add(key)
        self.plans.append(_Turn(ordinal, frame, identity, text, key))
        return True

    def confirm(self, messages: Sequence[BaseMessage]) -> _Turn | None:
        if not self.completed or not self.plans or not self.final:
            return None
        width = 2 * len(self.plans) + 1
        if len(messages) < width:
            return None
        tail = messages[-width:]
        end = tail[-1]
        if (
            not isinstance(end, AIMessage)
            or end.id != self.final.identity
            or end.tool_calls
            or end.invalid_tool_calls
            or end.content != self.final.text
        ):
            return None
        checklist = []
        for i, turn in enumerate(self.plans):
            ai, saved = tail[2 * i : 2 * i + 2]
            if (
                not isinstance(ai, AIMessage)
                or ai.id != turn.identity
                or ai.content != turn.text
                or ai.invalid_tool_calls
                or len(ai.tool_calls) != 1
                or ai.tool_calls[0].get("name") != ROOM_PLAN_TOOL
                or ai.tool_calls[0].get("id") != turn.call
                or not isinstance(saved, ToolMessage)
                or saved.tool_call_id != turn.call
                or saved.name != ROOM_PLAN_TOOL
                or saved.status != "success"
                or saved.artifact is not None
            ):
                return None
            try:
                checklist = plan_args(ai.tool_calls[0]["args"])
            except GateRejected:
                return None
            if not valid_plan_receipt(saved.content, checklist):
                return None
        if self.final.text.strip():
            return self.final
        if not checklist or any(item.status != "completed" for item in checklist):
            return None
        return self.plans[-1] if self.plans[-1].text.strip() else None

    async def verified_turn(
        self,
        db: AsyncSession,
        actor: OrgContext,
        conversation: Conversation,
        run_id: UUID,
    ) -> _Turn | None:
        if not self.completed or not self.final:
            return None
        if self.generation != await db.scalar(
            select(ConversationRun.owner_generation).where(
                ConversationRun.id == run_id, ConversationRun.conversation_id == conversation.id
            )
        ):
            return None
        saver = await loaded_conversation_checkpointer(conversation, actor, db=db)
        head = await run_checkpoint(conversation.id, run_id, saver=saver, tenant_id=actor.tenant_id)
        if head is None:
            return None
        return self.confirm(await checkpoint_messages(saver, head))
