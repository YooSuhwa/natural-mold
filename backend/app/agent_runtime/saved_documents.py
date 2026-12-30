"""Root chat tools for versioned documents; never delegated to tasks or rooms."""

from typing import Any
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware

from app.agent_runtime.runtime.interrupts import under_run_names
from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.studio_history import for_next_request
from app.agent_runtime.studio_turn import DraftOrder, respond
from app.config import settings
from app.guardrails.approval import has_approval_rules, with_approvals
from app.guardrails.run import effective_rules
from app.guardrails.tool_risk import blocked_names, interrupts_for
from app.tools.risk import ToolRiskLevel, attach_tool_risk, risk_metadata_dict
from app.tools.saved_documents import draft_context, reference_tools, revision_tools


class SavedDocumentMiddleware(AgentMiddleware):
    def __init__(self, tools, thread_id: str = ""):
        super().__init__()
        self.thread_id = thread_id
        self.tools = tools
        self.drafts = DraftOrder()

    async def awrap_model_call(self, request, handler):
        if not any(t.name == "read_studio_reference" for t in self.tools):
            return await handler(request)
        messages = for_next_request(request.messages)
        if messages is not request.messages:
            request = request.override(messages=messages)
        return await respond(request, handler)

    async def awrap_tool_call(self, request, handler):
        if self.thread_id and request.tool_call.get("name") in {
            "compose_studio_draft",
            "execute_in_skill",
        }:
            with draft_context(self.thread_id, request.state.get("messages", ())):
                return await handler(request)
        if request.tool_call.get("name") == "edit_file" and any(
            t.name == "read_studio_reference" for t in self.tools
        ):
            return await self.drafts.dispatch(request, handler)
        return await handler(request)


EDIT = "revise_saved_document"
EXPORT = "export_saved_pdf"
RULE = {"allowed_decisions": ["approve", "reject"]}


def enabled_for(cfg: AgentConfig, run_id: str | None, trigger: bool) -> bool:
    return bool(
        settings.artifact_revisions
        and settings.document_editor_enabled
        and run_id
        and cfg.run_path == "chat"
        and cfg.runtime_profile == "standard"
        and not trigger
        and cfg.room_execution is None
        and str(cfg.org_context.user_id) == (cfg.credential_subject_user_id or cfg.user_id)
        and (
            cfg.runtime_policy.source != "stored"
            or cfg.runtime_policy.effective.filesystem.mode == "artifact_write"
        )
    )


def tools_for(cfg: AgentConfig, run_id: str | None, trigger: bool, policy: Any):
    if not enabled_for(cfg, run_id, trigger) or not run_id:
        return [], policy
    try:
        tools = revision_tools(cfg.org_context, UUID(cfg.thread_id), UUID(run_id))
    except ValueError:
        return [], policy
    for tool in tools:
        if tool.name in {EDIT, EXPORT}:
            attach_tool_risk(
                tool,
                risk_metadata_dict(
                    ToolRiskLevel.WRITE_INTERNAL,
                    requires_approval=tool.name == EXPORT,
                    allowed_decisions=("approve", "reject"),
                ),
            )
    if cfg.tool_risk:
        blocked = blocked_names(cfg.tool_risk, tools)
        tools = [tool for tool in tools if tool.name not in blocked]
    decisions = _document_decisions(cfg, tools, policy)
    tools.extend(
        reference_tools(
            getattr(cfg, "agent_skills", None), checked=getattr(cfg, "unplanned_skills", False)
        )
    )
    layer = SavedDocumentMiddleware(tools, cfg.thread_id)
    return [layer], decisions


def _document_decisions(cfg: AgentConfig, tools: list, policy: Any):
    """Apply the same explicit restrictions to tools contributed by this middleware."""
    if policy is True:
        return True
    explicit = under_run_names(policy or {}, tools)
    rules = effective_rules(cfg)
    company = interrupts_for({}, tools, cfg.tool_risk) if cfg.tool_risk else {}
    decisions = dict(explicit)
    if isinstance(company, dict):
        decisions.update(
            {tool.name: company[tool.name] for tool in tools if company.get(tool.name)}
        )
    if rules and has_approval_rules(rules):
        guarded = with_approvals(decisions, tools, rules)
        decisions.update({tool.name: guarded[tool.name] for tool in tools})
    settings = cfg.runtime_policy.effective.tool_approval
    if cfg.legacy_document_approval or (
        settings
        and any(
            setting.mode != "never"
            for key, setting in settings.tools.items()
            if key in (EDIT, f"builtin:{EDIT}")
        )
    ):
        decisions[EDIT] = RULE
    decisions[EXPORT] = RULE
    return decisions
