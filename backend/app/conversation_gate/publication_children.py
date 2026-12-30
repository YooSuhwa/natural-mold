"""Keep scoped execution references from an already authorized AG-UI projection."""

from __future__ import annotations

import re
from typing import Any

from app.agent_runtime.ag_ui_v1_issuance import public_tool_result_id
from app.agent_runtime.write_failure import saved_write_failure, write_metadata, write_notice
from app.conversation_gate.decisions import GateReason, GateRejected
from app.conversation_gate.history_ids import checked_saved_id
from app.conversation_gate.ingress import inspect_text
from app.conversation_gate.policy import GatePolicy
from app.tools.keys import DELEGATION_TOOL

CHILD_ID = re.compile(r"child-[0-9a-f]{64}")
TOOL_CALL_ID = re.compile(r"tool-[0-9a-f]{64}")


async def public_web_tool_name(policy: GatePolicy, name: object) -> str:
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}", name):
        return "tool"
    return await inspect_text(policy, name, identifier="runtime", direction="egress")


class PublicationChildren:
    def __init__(self, policy: GatePolicy) -> None:
        self._policy = policy
        self._children: set[str] = set()
        self._issuers: dict[tuple[str | None, str], str | None] = {}

    def active(self, owner: object) -> bool:
        return owner is None or isinstance(owner, str) and owner in self._children

    async def project(self, frame: dict[str, Any]) -> list[dict[str, Any]]:
        kind = frame["type"]
        owner = frame.get("subagentRunId")
        if kind.startswith("SUBAGENT_"):
            return self._child(frame, kind, owner)
        if not self.active(owner):
            return []
        call = frame.get("toolCallId")
        if not isinstance(call, str) or not TOOL_CALL_ID.fullmatch(call):
            return []
        scope = (owner, call)
        event = {"type": kind, "toolCallId": call}
        if owner is not None:
            event["subagentRunId"] = owner
        if kind == "TOOL_CALL_START":
            parent = frame.get("parentMessageId")
            if parent is not None:
                if not isinstance(parent, str) or not 0 < len(parent) <= 200:
                    raise GateRejected(GateReason.UNSUPPORTED_FIELD)
                await checked_saved_id(self._policy, parent, direction="egress")
                event["parentMessageId"] = parent
            self._issuers[scope] = parent
            if self._policy.surface == "web_chat" and not owner:
                event["toolCallName"] = await public_web_tool_name(
                    self._policy, frame.get("toolCallName")
                )
                return [event]
            event["toolCallName"] = (
                DELEGATION_TOOL if frame.get("toolCallName") == DELEGATION_TOOL else "tool"
            )
            return [event]
        if scope not in self._issuers:
            return []
        if kind == "TOOL_CALL_END":
            return [event]
        if kind == "TOOL_CALL_RESULT" and frame.get("messageId") == public_tool_result_id(call):
            event.update(messageId=frame["messageId"], content="", role="tool")
            metadata = frame.get("metadata")
            if (
                isinstance(metadata, dict)
                and isinstance(moldy := metadata.get("moldy"), dict)
                and moldy.get("isError") is True
            ):
                event["metadata"] = {"moldy": {"isError": True}}
                if (
                    self._policy.surface == "web_chat"
                    and owner is None
                    and (outcome := saved_write_failure(frame))
                ):
                    event.update(content=write_notice(outcome), metadata=write_metadata(outcome))
            return [event]
        return []

    def _child(self, frame: dict[str, Any], kind: str, owner: object) -> list[dict[str, Any]]:
        if not isinstance(owner, str) or not CHILD_ID.fullmatch(owner):
            return []
        event: dict[str, Any] = {"type": kind, "subagentRunId": owner}
        if kind == "SUBAGENT_STARTED":
            parent = frame.get("parentSubagentRunId")
            if not self.active(parent) or owner in self._children:
                return []
            if parent is not None:
                event["parentSubagentRunId"] = parent
            event["name"] = "subagent"
            call = frame.get("parentToolCallId")
            if isinstance(call, str) and (parent, call) in self._issuers:
                issuer = self._issuers[parent, call]
                if frame.get("parentMessageId") in (None, issuer):
                    event["parentToolCallId"] = call
                    if issuer is not None:
                        event["parentMessageId"] = issuer
            self._children.add(owner)
            return [event]
        if owner not in self._children:
            return []
        if kind == "SUBAGENT_ERROR":
            if frame.get("code") == "CANCELLED":
                event.update(code="CANCELLED", message="Subagent cancelled.")
            else:
                event["message"] = "Subagent failed."
        elif kind == "SUBAGENT_FINISHED":
            outcome = frame.get("outcome")
            if isinstance(outcome, dict) and outcome.get("type") == "suspended":
                event["outcome"] = {"type": "suspended"}
        else:
            return []
        self._children.remove(owner)
        return [event]
