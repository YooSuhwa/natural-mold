import logging
from dataclasses import dataclass
from typing import Final, Literal

from langchain_core.tools import BaseTool

from app.approvals.tool_modes import Decision, ToolApprovalPlan, decide, grantable
from app.exceptions import ForbiddenError
from app.tools.keys import ToolRef, builtin_key
from app.tools.risk import ToolRiskLevel, get_tool_risk

type Preference = Literal["read_only", "standard"]
type Mode = Literal["read_only", "standard", "full"]
type Action = Literal[
    "chat",
    "read",
    "cancel",
    "mark_read",
    "reject",
    "pause",
    "upload",
    "prepare_documents",
    "build",
    "delegate",
    "link",
    "briefing",
    "work",
    "update",
    "approve",
    "save_draft",
    "remember",
    "tool",
]
DRAFT: Final = "moldy_save_private_draft"
DRAFT_REF: Final = ToolRef(builtin_key(DRAFT), DRAFT)
DRAFT_VERSION: Final = "private-text-v1"
DRAFT_DESTINATION: Final = "own-main-text-copy"
DRAFT_RISK: Final = ToolRiskLevel.WRITE_INTERNAL
READ_ACTIONS: Final = frozenset({"chat", "read", "cancel", "mark_read", "reject", "pause"})


type Event = Literal[
    "changed",
    "denied",
    "expired",
    "reconfirm",
    "duplicate",
    "preview",
    "approval",
    "saved",
    "unavailable",
]


def observe(event: Event, mode: Mode | None = None) -> None:
    logging.getLogger(__name__).info(
        "moldy_access event=%s mode=%s",
        event,
        mode if mode in ("standard", "read_only", "full") else "unspecified",
    )


def require_action(mode: Mode, action: Action) -> None:
    if mode == "read_only" and action not in READ_ACTIONS:
        observe("denied", mode)
        raise ForbiddenError(
            "ACCESS_READ_ONLY",
            "읽기 전용이라 변경할 수 없어요. 수정안을 대화에 작성할 수 있어요.",
        )


def reviewed_read(tool: BaseTool | None) -> bool:
    from app.agent_runtime.moldy_platform import NAME, VISUAL, PlatformRead
    from app.agent_runtime.recovery_read_tool import RecoverySafeReadTool
    from app.conversation_reference import ConversationReferenceTool
    from app.conversation_reference.tools import REFERENCE_TOOL_NAMES

    if tool is None or get_tool_risk(tool).risk_level != ToolRiskLevel.READ_ONLY:
        return False
    if type(tool) is RecoverySafeReadTool:
        return tool.name in ("current_datetime", "resolve_relative_date", "calculator")
    if type(tool) is ConversationReferenceTool:
        return tool.name in REFERENCE_TOOL_NAMES
    return type(tool) is PlatformRead and tool.name in (NAME, VISUAL)


@dataclass(frozen=True, slots=True)
class DraftDecision:
    existing: Decision
    eligible: bool

    def for_mode(self, mode: Mode) -> Decision:
        if mode == "read_only":
            return Decision("hidden", "access_read_only")
        if mode == "full" and self.eligible:
            return Decision("auto", "moldy_private_draft")
        return self.existing


def draft_decision(plan: ToolApprovalPlan) -> DraftDecision:
    base = decide(
        DRAFT_REF,
        DRAFT_RISK,
        plan.path,
        settings=plan.settings,
        company=plan.company,
        grants=plan.grants,
        legacy_always=plan.legacy_always,
    )
    eligible = (
        plan.path == "chat"
        and base == Decision("ask", "risk_default")
        and grantable(DRAFT_REF, DRAFT_RISK, settings=plan.settings, company=plan.company)
    )
    return DraftDecision(base, eligible)


def intersect(original: Mode, current: Mode, *, same_grant: bool) -> Mode:
    if original == "read_only" or current == "read_only":
        return "read_only"
    if original == current == "full" and same_grant:
        return "full"
    return "standard"
