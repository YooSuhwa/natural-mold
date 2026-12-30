"""Run one workflow editing turn against the saved draft and past chat."""

from functools import reduce
from typing import Any, cast
from uuid import UUID, uuid5

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langchain_core.messages.ai import UsageMetadata, add_usage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, MessagesState, StateGraph

from app.agent_runtime.message_utils import content_to_text
from app.agent_runtime.runtime_config import WorkflowEditGraphConfig
from app.database import tenant_session
from app.error_codes import conversation_not_found
from app.models.conversation import Conversation
from app.schemas.workflow import WorkflowEditProposal, WorkflowIssue
from app.services.system_credential_resolver import ResolvedSystemModel
from app.services.workflow_editor_conversation import (
    WORKFLOW_PROPOSAL_DATA,
    require_workflow_editor,
)
from app.workflows import ai_edit


class EditorState(MessagesState):
    workflow_revision: int


def _added_up(replies: list[Any]) -> UsageMetadata:
    """The usage of every reply behind one answer. Its price is known only if each has one."""
    usages = [dict(getattr(reply, "usage_metadata", None) or {}) for reply in replies]
    if not all("moldy_cost_usd_e8" in usage for usage in usages):
        for usage in usages:
            usage.pop("moldy_cost_usd_e8", None)
    return reduce(add_usage, cast("list[UsageMetadata]", usages))


def compile_workflow_editor(cfg: WorkflowEditGraphConfig, checkpointer: BaseCheckpointSaver[Any]):
    async def propose_edit(state: EditorState, config: RunnableConfig):
        messages = state["messages"]
        if not messages or not isinstance(messages[-1], HumanMessage):
            raise ValueError("Workflow editor requires a user message")
        thread = UUID(cfg.thread_id)
        run = (config.get("configurable") or {}).get("moldy_run_id")
        if not isinstance(run, str):
            raise ValueError("Workflow editor requires an owned run")
        run_id = UUID(run)
        revision = state["workflow_revision"]
        history = [
            ("user" if isinstance(message, HumanMessage) else "assistant", text)
            for message in messages[:-1]
            if isinstance(message, (HumanMessage, AIMessage))
            and (text := content_to_text(message.content))
        ][-20:]
        async with tenant_session(cfg.org_context) as db:
            conversation = await db.get(Conversation, thread)
            if (
                conversation is None
                or (await require_workflow_editor(db, conversation, cfg.org_context)).id
                != cfg.workflow_id
            ):
                raise conversation_not_found()
            model, _ = await ai_edit.system_edit_model(
                cfg.org_context,
                resolved=ResolvedSystemModel(
                    cfg.provider,
                    cfg.model_name,
                    cfg.api_key,
                    cfg.base_url,
                    tenant_credential=cfg.llm_credential_scope == "tenant",
                    credential_id=UUID(cfg.resolved_model_credential_id)
                    if cfg.resolved_model_credential_id
                    else None,
                ),
                run_id=run_id,
                agent_id=UUID(cfg.agent_id) if cfg.agent_id else None,
            )
            replies: list[Any] = []

            async def ask(messages: list[Any]) -> ai_edit.ModelTurn:
                turn = await model(messages)
                replies.append(turn.raw)
                return turn

            result = await ai_edit.assist(
                db,
                cfg.org_context,
                cfg.workflow_id,
                revision=revision,
                request=content_to_text(messages[-1].content),
                history=history,
                model=ask,
                book_usage=False,
            )
            await require_workflow_editor(db, conversation, cfg.org_context)
        proposal_id = uuid5(run_id, "workflow-edit-proposal")
        answer = AIMessage(id=str(proposal_id), content=result.message)
        if result.tokens_in or result.tokens_out:
            answer.usage_metadata = _added_up(replies)
        if result.kind != "proposal" or result.definition is None:
            return {"messages": [answer]}
        proposal = WorkflowEditProposal(
            proposal_id=proposal_id,
            kind=result.kind,
            message=result.message,
            plan=result.plan,
            definition=result.definition,
            issues=[WorkflowIssue.model_validate(issue.as_dict()) for issue in result.issues],
            base_revision=revision,
        )
        answer.additional_kwargs[WORKFLOW_PROPOSAL_DATA] = proposal.model_dump(mode="json")
        answer.tool_calls = [
            {
                "id": str(proposal_id),
                "name": WORKFLOW_PROPOSAL_DATA,
                "args": {
                    "proposal_id": str(proposal_id),
                    "base_revision": revision,
                    "plan": proposal.plan,
                },
            }
        ]
        return {
            "messages": [answer, ToolMessage(content="proposal", tool_call_id=str(proposal_id))]
        }

    return (
        StateGraph(EditorState)
        .add_node("propose_edit", propose_edit)
        .add_edge(START, "propose_edit")
        .add_edge("propose_edit", END)
        .compile(checkpointer=checkpointer)
    )
