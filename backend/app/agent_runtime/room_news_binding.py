"""Identify the approved news connection recorded on a physical Room run."""

from collections.abc import Iterable, Mapping
from typing import Any, NamedTuple
from uuid import UUID

from app.agent_runtime.runtime.interrupts import saved_interrupt_on
from app.conversation_gate.decisions import GateReason, GateRejected
from app.models.conversation_run import ConversationRun

NEWS_TOOL_FIELD = "room_connection_tool_id"
NEWS_CREDENTIAL_FIELD = "room_connection_credential_id"


class RoomNewsSelection(NamedTuple):
    tool_id: UUID
    credential_id: UUID


def news_approval_configured(configs: Iterable[Mapping[str, Any]] | None) -> bool:
    setting = saved_interrupt_on(configs).get("naver_search_news")
    return setting is True or setting in (
        {"allowed_decisions": ["approve", "reject"]},
        {"allowed_decisions": ["reject", "approve"]},
    )


def run_news_selection(run: ConversationRun) -> RoomNewsSelection | None:
    metadata = run.metadata_json or {}
    if NEWS_TOOL_FIELD not in metadata and NEWS_CREDENTIAL_FIELD not in metadata:
        return None
    try:
        return RoomNewsSelection(
            UUID(metadata[NEWS_TOOL_FIELD]), UUID(metadata[NEWS_CREDENTIAL_FIELD])
        )
    except (KeyError, TypeError, ValueError, AttributeError):
        raise GateRejected(GateReason.INVALID_ADMISSION) from None
