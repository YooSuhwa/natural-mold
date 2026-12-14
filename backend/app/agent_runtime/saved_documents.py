"""Root chat tools for versioned documents; never delegated to tasks or rooms."""

from typing import Any
from uuid import UUID

from langchain.agents.middleware import AgentMiddleware

from app.agent_runtime.runtime_config import AgentConfig
from app.agent_runtime.studio_turn import DraftOrder, respond
from app.config import settings
from app.tools.saved_documents import reference_tools, revision_tools


class SavedDocumentMiddleware(AgentMiddleware):
    def __init__(self, tools, thread_id: str = ""):
        super().__init__()
        self.thread_id = thread_id
        self.tools = tools
        self.drafts = DraftOrder()

    async def awrap_model_call(self, request, handler):
        if not any(t.name == "read_studio_reference" for t in self.tools):
            return await handler(request)
        return await respond(request, handler)

    async def awrap_tool_call(self, request, handler):
        if self.thread_id and request.tool_call.get("name") in {
            "compose_studio_draft",
            "execute_in_skill",
        }:
            from app.services.document_studio.chat_draft import chat

            with chat(self.thread_id, request.state.get("messages", ())):
                return await handler(request)
        if request.tool_call.get("name") == "edit_file" and any(
            t.name == "read_studio_reference" for t in self.tools
        ):
            return await self.drafts.dispatch(request, handler)
        return await handler(request)


EDIT = "revise_saved_document"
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
    tools.extend(reference_tools(getattr(cfg, "agent_skills", None)))
    layer = SavedDocumentMiddleware(tools, cfg.thread_id)
    return [layer], True if policy is True else {
        **(policy or {}),
        EDIT: RULE,
        "export_saved_pdf": RULE,
    }
